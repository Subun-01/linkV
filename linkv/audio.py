"""Microphone -> text, for ONE utterance (push-to-talk).

  record()      pw-record writes raw 16 kHz mono 16-bit samples to a pipe; we read 30 ms frames
                and the Endpointer decides when you have finished talking. The mic is closed at once.
  transcribe()  the samples go to whisper-cli through its stdin, the text comes back on stdout.

Privacy: the audio only ever exists as a Python bytes object and inside the two pipes.
It is never written to a file, not even to the RAM-backed runtime folder.
"""

import array
import io
import math
import os
import re
import statistics
import subprocess
import sys
import threading
import time
import wave

RATE = 16000
FRAME = 480                  # samples in 30 ms at 16 kHz
FRAME_BYTES = FRAME * 2      # 16-bit samples
FRAME_S = FRAME / RATE

# Loudness (RMS of one frame, 0..32767). Measured on the owner's PC: Unit 1 recordings had a
# background of about 2; the built-in mic live (gain at maximum) 1200-1500, about 2000 while the
# GPU loads the LLM; speech peaks 4000..17000. The second key press is the main way to finish;
# stopping on silence is a bonus (48/60 recordings mixed with the real room noise stop by themselves).
RAMP_FRAMES = 10             # first 300 ms: the mic is still switching on (measured 2, 4, 3, 17, 97, 395, 2093...)
CALIBRATE_FRAMES = 10        # next 300 ms: measure the room. Nothing is decided in these 600 ms.
START_RMS = 500              # speech: louder than max(START_RMS, START_X x room) for SPEECH_FRAMES in a row
START_X = 2.0
STOP_RMS = 250               # silence: quieter than max(STOP_RMS, STOP_X x room) (below START: hysteresis)
STOP_X = 1.5
SPEECH_FRAMES = 3            # 90 ms: a click or a tap on the desk is shorter
END_SILENCE_S = 0.8          # this much silence after speech = you finished
NO_SPEECH_S = 5.0            # nobody spoke within this = give up, whisper never runs
MAX_S = 8.0                  # hard cap on one utterance
NOISE_MAX = 2500             # the room is never assumed louder than this (see Endpointer)

HOME = os.path.expanduser("~/.local/share/linkv")
WHISPER_DIR = os.path.join(HOME, "src/whisper/tree/build-vulkan/bin")
WHISPER_MODEL = os.path.join(HOME, "models/ggml-small.en.bin")
STT_TIMEOUT = 15             # seconds for whisper (measured about 0.6 s; first call about 3 s)


class AudioError(Exception):
    """The mic or whisper failed. Text is safe to show."""


def rms(frame):
    """Loudness of one frame of 16-bit samples (machine byte order, little-endian on x86)."""
    a = array.array("h", frame)
    return math.sqrt(sum(x * x for x in a) / len(a)) if a else 0.0


class Endpointer:
    """Feed it 30 ms frames; it answers "listen", "done" (speech then silence) or "nothing"."""

    def __init__(self):
        self.frames = 0
        self.room = []           # loudness of the CALIBRATE_FRAMES frames after the ramp
        self.noise = None        # the room's background: their MEDIAN (see feed)
        self.loud = 0            # loud frames in a row (before speech)
        self.quiet = 0           # quiet frames in a row (after speech)
        self.speaking = False
        self.peak = 0.0          # loudest frame (for the diagnostic log line, numbers only)
        self.last = []           # loudness of the last 33 frames (1 s)
        self.why = None          # what ended it: silence | cap | no speech

    def feed(self, frame):
        level = rms(frame)
        self.frames += 1
        if self.frames <= RAMP_FRAMES:
            return "listen"                            # the mic is still switching on: ignore
        if self.noise is None:
            # Measure the room. Median, not minimum: one click or one quiet frame cannot fool it.
            # Capped: if you already talk in these 300 ms, loud speech is still heard.
            self.room.append(level)
            if len(self.room) == CALIBRATE_FRAMES:
                self.noise = min(statistics.median(self.room), NOISE_MAX)
            return "listen"
        noise = self.noise
        self.peak = max(self.peak, level)
        self.last = (self.last + [level])[-33:]
        if not self.speaking:
            self.loud = self.loud + 1 if level >= max(START_RMS, START_X * noise) else 0
            self.speaking = self.loud >= SPEECH_FRAMES
            if not self.speaking and self.frames * FRAME_S >= NO_SPEECH_S:
                self.why = "no speech"
                return "nothing"
        else:
            self.quiet = self.quiet + 1 if level < max(STOP_RMS, STOP_X * noise) else 0
            if self.quiet * FRAME_S >= END_SILENCE_S:
                self.why = "silence"
                return "done"
        if self.frames * FRAME_S >= MAX_S:            # reached only while speaking: without
            self.why = "cap"                           # speech, "no speech" ended it at 5 s
            return "done"
        return "listen"


def record_argv():
    return ["pw-record", "--raw", "--rate", str(RATE), "--channels", "1", "--format", "s16", "-"]


def record(stop=None, argv=None):
    """Record ONE utterance. Returns the samples (bytes), or None if nobody spoke.

    stop: a threading.Event; setting it (second hotkey press) ends the recording. After the
    600 ms start the recording is ALWAYS kept then, speech detected or not: in a noisy room
    loudness cannot tell, so whisper decides (no words = "I didn't catch that").
    """
    try:
        p = subprocess.Popen(argv or record_argv(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL)
    except OSError as exc:
        raise AudioError(f"cannot start the microphone: {exc}") from None
    # Watchdog: if the mic hangs, kill pw-record so the read below returns instead of blocking forever.
    watchdog = threading.Timer(MAX_S + 2, p.kill)
    watchdog.start()
    pcm, ep, result = bytearray(), Endpointer(), "listen"
    try:
        while result == "listen":
            frame = p.stdout.read(FRAME_BYTES)          # blocks about 30 ms
            if len(frame) < FRAME_BYTES:
                raise AudioError("the microphone stopped")
            pcm += frame
            result = ep.feed(frame)
            if stop is not None and stop.is_set() and result == "listen":
                result, ep.why = ("done" if ep.noise is not None else "nothing"), "second press"
    finally:
        watchdog.cancel()
        p.kill()                                         # close the mic NOW (GNOME's mic icon goes away)
        p.wait()
        p.stdout.close()
    log_levels(ep)
    return bytes(pcm) if result == "done" else None


def log_levels(ep):
    """One line of NUMBERS to tune the thresholds for your room. No audio, no words."""
    if ep.noise is None:
        return
    q = sorted(ep.last) or [0]
    pick = lambda f: round(q[min(len(q) - 1, int(f * len(q)))])
    print(time.strftime("%H:%M:%S"), f"audio levels: room {ep.noise:.0f} (speech >= {max(START_RMS, START_X * ep.noise):.0f}, "
          f"silence < {max(STOP_RMS, STOP_X * ep.noise):.0f}), loudest {ep.peak:.0f}, "
          f"last second p10/p50/p90 {pick(.1)}/{pick(.5)}/{pick(.9)}, ended by {ep.why}",
          file=sys.stderr, flush=True)


def to_wav(pcm):
    """Raw samples -> WAV bytes in memory (whisper needs the header to know the format)."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm)
    return buf.getvalue()


# whisper's "initial prompt": text it treats as what came before, so it expects these words.
# Measured on the 60 Unit 1 recordings (written once from the tool list, not tuned on them):
#   quiet       WER 20.0% -> 16.2%, rules right 25 -> 28 of 33, rules wrong 0 -> 0
#   room noise  WER 34.4% -> 25.3%, rules right 18 -> 25 of 33, rules wrong 0 -> 0
PROMPT = ("Voice commands for a computer: volume up, volume down, mute, play, pause, next track, "
          "previous track, lock the screen, suspend, shut down, restart, battery, memory, CPU, "
          "temperature, GPU, disk space, linkONE, phones.")


def whisper_argv():
    # -f - : audio from stdin;  -otxt -of - : plain text to stdout;  -dev 1 : Vulkan device 1 = RTX 2050
    return [os.path.join(WHISPER_DIR, "whisper-cli"), "-m", WHISPER_MODEL, "-f", "-", "-otxt", "-of", "-",
            "-nt", "-np", "-l", "en", "-dev", "1", "-t", "4", "--prompt", PROMPT]


NOISE = re.compile(r"\[[^\]]*\]|\([^)]*\)|\*[^*]*\*")     # [BLANK_AUDIO], (music), *coughs*


def clean(text):
    """whisper's output -> the sentence, without sound annotations. '' if nothing was said."""
    t = " ".join(NOISE.sub(" ", text).split())
    return t if re.search(r"[A-Za-z0-9]", t) else ""


def transcribe(pcm, argv=None, timeout=STT_TIMEOUT):
    """Samples -> text ('' if whisper heard no words). Raises AudioError if whisper fails."""
    env = dict(os.environ, LD_LIBRARY_PATH=WHISPER_DIR)
    try:
        r = subprocess.run(argv or whisper_argv(), input=to_wav(pcm), capture_output=True,
                           timeout=timeout, env=env)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AudioError(f"speech recognition could not run: {type(exc).__name__}") from None
    if r.returncode != 0:
        raise AudioError(f"speech recognition failed (exit {r.returncode})")
    return clean(r.stdout.decode("utf-8", "replace"))


def listen(stop=None, ended=None):
    """Mic -> text for one utterance. None = nobody spoke. Raises AudioError.
    ended(): called the moment the recording is kept, BEFORE whisper runs (the "got it" beep).
    Logs timings only (how long you spoke, how long whisper took), never the words."""
    pcm = record(stop)
    if pcm is None:
        return None
    if ended:
        ended()
    t = time.monotonic()
    text = transcribe(pcm)
    print(time.strftime("%H:%M:%S"), f"audio: {len(pcm) / 2 / RATE:.1f} s recorded, whisper {round((time.monotonic() - t) * 1000)} ms",
          file=sys.stderr, flush=True)
    return text
