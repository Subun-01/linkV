"""Tests for linkv/audio.py. FAKE pw-record and FAKE whisper-cli: no microphone, no model.

One opt-in test uses the REAL whisper on the GPU and your Unit 1 recording 002:
    LINKV_GPU_TESTS=1 pytest tests/test_audio.py
"""

import array
import os
import re
import sys
import threading
import time

import pytest

from linkv import audio as A

HERE = os.path.dirname(os.path.abspath(__file__))
FAKE_MIC = [sys.executable, os.path.join(HERE, "fake_pwrecord.py")]
FAKE_STT = [sys.executable, os.path.join(HERE, "fake_whisper.py")]


def level(v):
    """One 30 ms frame whose loudness (RMS) is exactly v."""
    return array.array("h", [v, -v] * (A.FRAME // 2)).tobytes()


SIL, TONE = level(0), level(3000)


def run(frames):
    """Feed frames until the Endpointer decides. -> (answer, frame number it decided at)."""
    ep = A.Endpointer()
    for n, f in enumerate(frames, 1):
        r = ep.feed(f)
        if r != "listen":
            return r, n
    return "listen", None


def forever(f):
    while True:
        yield f


def seq(*parts):
    """seq((SIL, 10), (TONE, 33), SIL) -> 10 silent, 33 loud, then silence forever."""
    for p in parts:
        if isinstance(p, tuple):
            yield from [p[0]] * p[1]
        else:
            yield from forever(p)


# ---- loudness and the endpointer (frame = 30 ms) -------------------------------------------
def test_rms():
    assert A.rms(level(1234)) == 1234 and A.rms(SIL) == 0 and A.rms(b"") == 0


# Frames 1-10 (300 ms): the mic is switching on, ignored. Frames 11-20: the room is measured.
# Decisions start at frame 21.
CAL = (SIL, 20)


def test_speech_then_silence_is_done_after_08_s():
    assert run(seq(CAL, (TONE, 33), SIL)) == ("done", 20 + 33 + 27)          # 27 frames = 0.81 s


def test_nobody_speaks():
    assert run(seq(SIL)) == ("nothing", 167)                                  # 167 frames = 5.01 s


def test_a_click_is_not_speech_but_90_ms_is():
    assert run(seq(CAL, (TONE, 2), SIL)) == ("nothing", 167)
    assert run(seq(CAL, (TONE, 3), SIL)) == ("done", 20 + 3 + 27)


def test_a_short_pause_does_not_end_the_sentence():
    assert run(seq(CAL, (TONE, 10), (SIL, 26), (TONE, 10), SIL)) == ("done", 20 + 10 + 26 + 10 + 27)


def test_someone_who_never_stops_is_cut_at_8_s():
    assert run(seq(CAL, TONE)) == ("done", 267)                               # 267 frames = 8.01 s


def test_thresholds_are_exact():
    assert run(seq(CAL, (level(A.START_RMS), 3), SIL)) == ("done", 50)        # START counts as loud
    assert run(seq(CAL, (level(A.START_RMS - 1), 3), SIL))[0] == "nothing"
    assert run(seq(CAL, (TONE, 3), level(A.STOP_RMS - 1))) == ("done", 50)    # below STOP = silence
    assert run(seq(CAL, (TONE, 3), level(A.STOP_RMS))) == ("done", 267)       # STOP itself is not


def test_noisy_room_raises_both_thresholds():
    noise = level(400)              # room 400: speech >= 2 x 400 = 800, silence < 1.5 x 400 = 600
    assert run(seq((noise, 20), (level(799), 20), noise))[0] == "nothing"
    assert run(seq((noise, 20), (level(800), 20), noise)) == ("done", 20 + 20 + 27)
    assert run(seq((noise, 20), (level(800), 20), level(600))) == ("done", 267)   # 600 is not silence
    assert run(seq((noise, 20), (level(800), 20), level(599))) == ("done", 20 + 20 + 27)


def test_loud_frames_must_be_in_a_row():
    assert run(seq(CAL, (TONE, 2), (SIL, 1), (TONE, 2), SIL)) == ("nothing", 167)


def test_the_ramp_is_exactly_10_frames():
    """Frame 10 belongs to the ramp: if it were measured, the room would be 400, not 200."""
    room = seq((level(9000), 10), (level(400), 5), (SIL, 5), (level(700), 3), SIL)
    assert run(room) == ("done", 20 + 3 + 27)                      # room 200: 700 >= 500 is speech


def test_the_mic_ramp_is_ignored():
    """The real mic starts near 0 and overshoots; only frames 11-20 measure the room."""
    assert run(seq((level(9000), 10), (SIL, 10), (TONE, 3), SIL)) == ("done", 20 + 3 + 27)


def test_room_is_the_median_not_the_quietest_frame():
    """One quiet frame and one click inside the measurement cannot fool a median.
    With the minimum (0) the threshold would be 500 and 799 would count as speech."""
    room = seq((SIL, 10), (SIL, 1), (level(9000), 1), (level(400), 8), (level(799), 20), level(400))
    assert run(room)[0] == "nothing"


def test_loud_speech_during_the_measurement_is_still_heard():
    """You already talk at 300-600 ms: the room is capped at NOISE_MAX, so 2 x 2500 = 5000."""
    assert run(seq((SIL, 10), (level(6000), 15), SIL)) == ("done", 25 + 27)
    assert run(seq((SIL, 10), (level(4999), 15), SIL))[0] == "nothing"


def test_room_is_capped_at_noise_max():
    loud_room = level(3000)                                    # above NOISE_MAX = 2500
    assert run(seq((loud_room, 20), (level(5000), 3), loud_room)) == ("done", 20 + 3 + 27)
    assert run(seq((loud_room, 20), (level(4999), 3), loud_room))[0] == "nothing"


def test_nothing_is_decided_while_measuring():
    assert run(seq((SIL, 10), (TONE, 9), SIL))[0] == "nothing"  # 9 loud frames, all in the measurement


# ---- record(): FAKE pw-record, real pipes, real time ----------------------------------------
@pytest.fixture
def mic(monkeypatch, tmp_path):
    """Use the FAKE mic. Returns a function that sets its mode and gives the pid file path."""
    pidfile = tmp_path / "pid"
    monkeypatch.setattr(A, "record_argv", lambda: FAKE_MIC)
    monkeypatch.setenv("FAKE_PIDFILE", str(pidfile))

    def use(mode):
        monkeypatch.setenv("FAKE_MIC", mode)
        return pidfile
    return use


def gone(pidfile):
    """True if the fake mic process no longer exists (the mic was closed)."""
    pid = int(pidfile.read_text())
    return not os.path.exists(f"/proc/{pid}") or open(f"/proc/{pid}/stat").read().split()[2] == "Z"


def test_record_returns_the_utterance_and_closes_the_mic(mic, capsys):
    pidfile = mic("speech")
    pcm = A.record()
    assert len(pcm) == (20 + 33 + 27) * A.FRAME_BYTES
    assert gone(pidfile)
    line = capsys.readouterr().err.strip()
    assert line[8:] == (" audio levels: room 0 (speech >= 500, silence < 250), loudest 3000, "
                        "last second p10/p50/p90 0/0/3000, ended by silence")
    assert time.strptime(line[:8], "%H:%M:%S")


@pytest.mark.parametrize("frames,why", [        # lambdas: a generator can be used only once
    (lambda: seq(CAL, (TONE, 3), SIL), "silence"), (lambda: seq(CAL, TONE), "cap"), (lambda: seq(SIL), "no speech")])
def test_endpointer_says_why_it_ended(frames, why):
    ep = A.Endpointer()
    for f in frames():
        if ep.feed(f) != "listen":
            break
    assert ep.why == why


def test_second_press_is_logged_as_the_reason(mic, capsys):
    mic("talk")
    stop = threading.Event()
    threading.Timer(0.9, stop.set).start()
    A.record(stop)
    assert "ended by second press" in capsys.readouterr().err


def test_record_nobody_spoke(mic, monkeypatch, capsys):
    monkeypatch.setattr(A, "NO_SPEECH_S", 0.3)
    pidfile = mic("silence")
    assert A.record() is None and gone(pidfile)
    assert capsys.readouterr().err.strip()[8:] == (" audio levels: room 0 (speech >= 500, silence < 250), "
                                                   "loudest 0, last second p10/p50/p90 0/0/0, ended by no speech")


def test_second_press_ends_recording_early(mic):
    mic("talk")
    stop = threading.Event()
    threading.Timer(0.9, stop.set).start()
    t = time.monotonic()
    pcm = A.record(stop)
    assert pcm and time.monotonic() - t < 2                  # not the 8 s cap


def test_second_press_keeps_the_audio_even_if_loudness_saw_no_speech(mic):
    """In a noisy room loudness cannot tell; whisper decides (option B)."""
    mic("silence")
    stop = threading.Event()
    threading.Timer(0.9, stop.set).start()
    assert A.record(stop)


def test_second_press_within_the_first_600_ms_means_nothing(mic):
    mic("silence")
    stop = threading.Event()
    stop.set()
    assert A.record(stop) is None


def test_mic_dies(mic):
    mic("die")
    with pytest.raises(A.AudioError, match="^the microphone stopped$"):
        A.record()


def test_mic_hangs_watchdog_kills_it(mic, monkeypatch):
    monkeypatch.setattr(A, "MAX_S", 0.5)
    pidfile = mic("hang")
    t = time.monotonic()
    with pytest.raises(A.AudioError):
        A.record()
    assert 2.4 < time.monotonic() - t < 3.3 and gone(pidfile)     # watchdog = MAX_S + 2 s


def test_no_pw_record_installed():
    with pytest.raises(A.AudioError, match="cannot start"):
        A.record(argv=["/nonexistent/pw-record"])


# ---- transcribe(): FAKE whisper ---------------------------------------------------------------
@pytest.fixture
def stt(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)                    # so we can see that no file is ever written
    monkeypatch.setattr(A, "whisper_argv", lambda: FAKE_STT)
    return tmp_path


def test_transcribe_sends_a_wav_and_cleans_the_text(stt, monkeypatch):
    seen = stt / "seen"
    monkeypatch.setenv("FAKE_SEEN", str(seen))
    monkeypatch.setenv("FAKE_TEXT", " [BLANK_AUDIO] Turn the volume down. ")
    assert A.transcribe(TONE * 50) == "Turn the volume down."
    seconds, libs = seen.read_text().split("\n")
    assert float(seconds) == pytest.approx(1.5)                     # 50 frames x 30 ms arrived
    assert libs == A.WHISPER_DIR                                    # the real whisper needs its libs
    assert os.listdir(stt) == ["seen"]                            # no audio file anywhere


@pytest.mark.parametrize("mode,timeout,msg", [
    ("fail", 15, "speech recognition failed (exit 1)"),
    ("slow", 1, "speech recognition could not run: TimeoutExpired")])
def test_whisper_problems_are_errors(stt, monkeypatch, mode, timeout, msg):
    monkeypatch.setenv("FAKE_STT", mode)
    with pytest.raises(A.AudioError) as e:
        A.transcribe(TONE, timeout=timeout)
    assert str(e.value) == msg


def test_whisper_missing():
    with pytest.raises(A.AudioError) as e:
        A.transcribe(TONE, argv=["/nonexistent/whisper-cli"])
    assert str(e.value) == "speech recognition could not run: FileNotFoundError"


def test_whisper_invalid_utf8_does_not_crash(stt, monkeypatch):
    monkeypatch.setenv("FAKE_STT", "badutf8")
    assert A.transcribe(TONE) == "lock \ufffd\ufffd it"


@pytest.mark.parametrize("raw,want", [
    (" Turn the volume down.\n", "Turn the volume down."),
    ("[BLANK_AUDIO]\n", ""),
    ("(music) play it", "play it"),
    ("*coughs* lock it", "lock it"),
    ("OK.", "OK."),                                     # capitals only are still words
    (" ... \n", ""),
    ("", ""),
])
def test_clean(raw, want):
    assert A.clean(raw) == want


def test_wav_header_matches_the_mic_format():
    import io
    import wave
    w = wave.open(io.BytesIO(A.to_wav(TONE)))
    assert (w.getframerate(), w.getnchannels(), w.getsampwidth(), w.readframes(10**6)) == (16000, 1, 2, TONE)


def test_commands_are_exactly_these():
    """The argv lists ARE the contract with pw-record and whisper-cli: pipes, not files."""
    assert A.record_argv() == ["pw-record", "--raw", "--rate", "16000", "--channels", "1", "--format", "s16", "-"]
    assert A.whisper_argv() == [A.WHISPER_DIR + "/whisper-cli", "-m", A.WHISPER_MODEL, "-f", "-",
                                "-otxt", "-of", "-", "-nt", "-np", "-l", "en", "-dev", "1", "-t", "4",
                                "--prompt", A.PROMPT]                  # the prompt: ONE argv item


# ---- listen(): both together -------------------------------------------------------------------
def test_listen(mic, stt, monkeypatch, capsys):
    mic("speech")
    assert A.listen() == "Turn the volume down."
    line = capsys.readouterr().err.strip().splitlines()[-1]
    m = re.fullmatch(r"\d\d:\d\d:\d\d audio: 2\.4 s recorded, whisper (\d+) ms", line)
    assert m and 10 <= int(m.group(1)) <= 5000                       # timings, never words


def test_listen_passes_the_second_press_on(mic, stt):
    mic("talk")
    stop = threading.Event()
    threading.Timer(0.9, stop.set).start()
    t = time.monotonic()
    assert A.listen(stop) == "Turn the volume down." and time.monotonic() - t < 3


def test_listen_nobody_spoke_never_runs_whisper(mic, stt, monkeypatch):
    monkeypatch.setattr(A, "NO_SPEECH_S", 0.3)
    monkeypatch.setenv("FAKE_STT", "fail")         # would raise if whisper ran
    mic("silence")
    ended = []
    assert A.listen(ended=lambda: ended.append(1)) is None and ended == []    # no "got it" beep


def test_listen_says_ended_before_whisper_runs(mic, stt, monkeypatch):
    mic("speech")
    order = []
    real = A.transcribe
    monkeypatch.setattr(A, "transcribe", lambda pcm: order.append("whisper") or real(pcm))
    assert A.listen(ended=lambda: order.append("ended")) == "Turn the volume down."
    assert order == ["ended", "whisper"]


# ---- the REAL whisper (opt-in) ---------------------------------------------------------------
@pytest.mark.skipif(os.environ.get("LINKV_GPU_TESTS") != "1", reason="real GPU test: set LINKV_GPU_TESTS=1")
def test_real_whisper_on_a_unit1_recording(mic):
    wav = os.path.join(HERE, "..", "bench", "wavs", "002.wav")     # "make it louder", Unit 1 WER 0
    if not os.path.exists(wav):
        pytest.skip("bench/wavs/002.wav not recorded")
    mic("wav:" + wav)                              # the FAKE mic plays YOUR recording into the real chain
    text = A.listen()
    assert text.lower().strip(".!") == "make it louder"


# ---- mutation-testing safety (tests/conftest.py) ---------------------------------------------
def test_a_mutants_test_process_volunteers_to_be_killed_first():
    """In a child process, so this test run's own OOM score is not changed."""
    import subprocess
    code = ("import conftest; conftest.pytest_sessionstart(None); "
            "print(open('/proc/self/oom_score_adj').read().strip())")
    run = lambda env: subprocess.run([sys.executable, "-c", code], cwd=HERE, capture_output=True,
                                     text=True, env=dict(os.environ, **env)).stdout.strip()
    assert run({"MUTANT_UNDER_TEST": "linkv.audio.x_rms__mutmut_3"}) == "1000"
    assert run({"MUTANT_UNDER_TEST": "stats"}) != "1000"          # mutmut itself: unchanged
    assert run({"MUTANT_UNDER_TEST": ""}) != "1000"
