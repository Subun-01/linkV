"""Speech output: text -> Piper -> pw-play. Plus short beeps (earcons).

Why Piper is a SEPARATE program: piper1-gpl is GPL-3.0 and needs onnxruntime. It lives in its own
venv (~/.local/share/linkv/piper-venv, see models/piper-requirements.txt) and linkV never imports
it: we start it and talk through pipes. Text goes in on stdin (never on the command line, so a
reply cannot become an option), raw audio comes out on stdout and flows straight into pw-play.
Nothing is written to disk.

One sound at a time: a new sound, or stop() (a key press), cuts the current one.
"""

import array
import math
import os
import re
import subprocess
import threading

HOME = os.path.expanduser("~/.local/share/linkv")
PIPER_PY = os.path.join(HOME, "piper-venv/bin/python")
VOICE = os.path.join(HOME, "models/en_US-joe-medium.onnx")     # CC0 voice
VOICE_RATE = 22050               # from the voice's .onnx.json
MAX_CHARS = 300                  # longer replies are cut at a word boundary
BEEP_RATE = 22050


def piper_argv():
    # --output-raw: stream raw 16-bit mono audio to stdout. Without an output option Piper would
    # write output.wav into the current folder, so this flag must always be there.
    return [PIPER_PY, "-m", "piper", "-m", VOICE, "--output-raw"]


def play_argv(rate):
    return ["pw-play", "--raw", "--rate", str(rate), "--channels", "1", "--format", "s16", "-"]


def speakable(text):
    """Reply text -> what Piper should read: one line, no control characters, at most MAX_CHARS."""
    t = re.sub(r"^\[dry-run\]\s*", "Dry run. ", str(text))
    t = " ".join(re.sub(r"[\x00-\x1f\x7f]", " ", t).split())
    if len(t) > MAX_CHARS:
        t = t[:MAX_CHARS].rsplit(" ", 1)[0] + "."
    return t


def tone(notes, rate=BEEP_RATE, volume=0.3):
    """[(frequency Hz, seconds), ...] -> raw 16-bit samples, with 5 ms fades (no clicks)."""
    out = array.array("h")
    for freq, secs in notes:
        n = int(rate * secs)
        fade = max(1, int(rate * 0.005))
        for i in range(n):
            env = min(1.0, i / fade, (n - 1 - i) / fade)
            out.append(int(32767 * volume * env * math.sin(2 * math.pi * freq * i / rate)))
    return out.tobytes()


BEEPS = {                        # rising = "speak now", falling = "got it", low = "no"
    "listen": tone([(660, 0.07), (880, 0.07)]),
    "done": tone([(880, 0.06), (660, 0.06)]),
    "error": tone([(330, 0.15)]),
}


class Speaker:
    """say(text) and beep(kind) play in the background; stop() cuts whatever is playing.
    Best effort: if Piper or pw-play is missing, linkV still works, just silently."""

    def __init__(self, piper=piper_argv, play=play_argv, log=lambda msg: None):
        self.piper, self.play, self.log = piper, play, log
        self.lock = threading.Lock()
        self.procs = []              # what is playing now: [piper, pw-play] or [pw-play]
        self.warned = False

    def say(self, text):
        text = speakable(text)
        if not text:
            return
        with self.lock:
            self._stop()
            try:
                # stderr to DEVNULL: Piper's log could contain the text, and our log never may
                piper = subprocess.Popen(self.piper(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL)
                try:
                    play = subprocess.Popen(self.play(VOICE_RATE), stdin=piper.stdout,
                                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                except OSError:
                    piper.kill()
                    piper.wait()
                    raise
                piper.stdout.close()     # pw-play holds the read end; Piper gets SIGPIPE if it stops
                piper.stdin.write(text.encode() + b"\n")
                piper.stdin.close()      # end of input: Piper speaks this one line, then exits
            except OSError as exc:       # BrokenPipeError is an OSError too
                self._problem(exc)
                return
            self.procs = [piper, play]

    def beep(self, kind, wait=False):
        """wait=True: return only when the beep has finished (the mic must not hear it)."""
        with self.lock:
            self._stop()
            try:
                play = subprocess.Popen(self.play(BEEP_RATE), stdin=subprocess.PIPE,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                play.stdin.write(BEEPS[kind])
                play.stdin.close()
            except OSError as exc:
                self._problem(exc)
                return
            self.procs = [play]
        if wait:
            try:
                play.wait(timeout=2)         # a beep is 0.15 s; 2 s = the sound server is stuck
            except subprocess.TimeoutExpired:
                self.stop()

    def stop(self):
        with self.lock:
            self._stop()

    def playing(self):
        with self.lock:
            return any(p.poll() is None for p in self.procs)

    def _stop(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
            p.wait()                     # reap: no zombie processes left behind
        self.procs = []

    def _problem(self, exc):
        if not self.warned:              # say it once in the log, not on every reply
            self.log(f"speech output unavailable: {type(exc).__name__}: {exc}")
            self.warned = True


class Silent:
    """Same methods as Speaker, no sound: `linkv daemon --quiet`, and the default in tests."""

    def say(self, text):
        pass

    def beep(self, kind, wait=False):
        pass

    def stop(self):
        pass

    def playing(self):
        return False
