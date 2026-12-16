"""Tests for linkv/tts.py with a FAKE Piper and a FAKE pw-play: no model, no sound.

One opt-in test runs the REAL Piper (CPU) into the FAKE pw-play, so still no sound:
    LINKV_GPU_TESTS=1 pytest tests/test_tts.py
"""

import array
import os
import sys
import time

import pytest

from linkv import tts as S

HERE = os.path.dirname(os.path.abspath(__file__))
FAKE_PIPER = [sys.executable, os.path.join(HERE, "fake_piper.py")]


def fake_play(rate):
    return [sys.executable, os.path.join(HERE, "fake_pwplay.py"), "--rate", str(rate)]


@pytest.fixture
def box(monkeypatch, tmp_path):
    """A Speaker wired to the fakes; files tell us what Piper heard and what pw-play received."""
    monkeypatch.chdir(tmp_path)                   # so we can see that nothing is written here
    heard, played, logs = tmp_path / "heard", tmp_path / "played", []
    monkeypatch.setenv("FAKE_HEARD", str(heard))
    monkeypatch.setenv("FAKE_PLAYED", str(played))
    sp = S.Speaker(piper=lambda: FAKE_PIPER, play=fake_play, log=logs.append)

    def wait():
        for _ in range(200):
            if not sp.playing():
                return
            time.sleep(0.02)
        raise AssertionError("still playing")
    return type("Box", (), dict(sp=sp, heard=heard, played=played, logs=logs, wait=staticmethod(wait),
                                dir=tmp_path))


def test_say_sends_the_text_on_stdin_and_the_audio_to_pw_play(box, capfd):
    box.sp.say("Volume down.")
    box.wait()
    assert box.heard.read_bytes() == b"Volume down.\n"
    assert box.played.read_text() == f"{2 * len(b'Volume down.\n')} 22050\n"   # all of Piper's audio, at its rate
    assert sorted(os.listdir(box.dir)) == ["heard", "played"]               # no audio file anywhere
    out, err = capfd.readouterr()
    assert "Volume" not in out + err and "chatter" not in out + err        # their logs never reach ours


def test_stop_cuts_a_long_reply_at_once(box, monkeypatch):
    monkeypatch.setenv("FAKE_PIPER", "long")
    box.sp.say("a long story")
    time.sleep(0.3)
    assert box.sp.playing()
    t = time.monotonic()
    box.sp.stop()
    assert time.monotonic() - t < 1 and not box.sp.playing() and box.sp.procs == []


def test_a_new_sound_cuts_the_old_one(box, monkeypatch):
    monkeypatch.setenv("FAKE_PIPER", "long")
    box.sp.say("first")
    time.sleep(0.2)
    first = list(box.sp.procs)
    monkeypatch.setenv("FAKE_PIPER", "normal")
    box.sp.say("second")
    assert all(p.poll() is not None for p in first)                        # the first chain is gone
    box.wait()
    assert box.heard.read_bytes() == b"second\n"


def test_beep_plays_exact_samples_and_can_wait(box, monkeypatch, capfd):
    monkeypatch.setenv("FAKE_PLAY", "slow")
    t = time.monotonic()
    box.sp.beep("listen", wait=True)
    assert time.monotonic() - t >= 0.5 and not box.sp.playing()            # returned after the end
    assert box.played.read_text() == f"{len(S.BEEPS['listen'])} 22050\n"
    out, err = capfd.readouterr()
    assert "chatter" not in out + err


def test_a_stuck_sound_server_does_not_hang_the_beep(box, monkeypatch):
    monkeypatch.setenv("FAKE_PLAY", "hang")
    t = time.monotonic()
    box.sp.beep("listen", wait=True)
    assert 1.5 < time.monotonic() - t < 2.6 and not box.sp.playing() and box.sp.procs == []


def test_beep_without_wait_returns_at_once(box, monkeypatch):
    monkeypatch.setenv("FAKE_PLAY", "slow")
    t = time.monotonic()
    box.sp.beep("error")
    assert time.monotonic() - t < 0.4 and box.sp.playing()
    box.sp.stop()


@pytest.mark.parametrize("missing", ["piper", "play"])
def test_missing_programs_mean_silence_not_errors(box, missing):
    nothing = lambda *a: ["/nonexistent/program"]
    sp = S.Speaker(piper=nothing if missing == "piper" else (lambda: FAKE_PIPER),
                   play=nothing if missing == "play" else fake_play, log=box.logs.append)
    sp.say("hello")
    sp.say("hello again")
    assert sp.procs == []
    sp.beep("done")                                                        # beeps need only pw-play
    assert (sp.procs == []) == (missing == "play")
    sp.stop()
    assert len(box.logs) == 1                                              # said once, not each time
    assert box.logs[0].startswith("speech output unavailable: FileNotFoundError")


def test_beeps_alone_failing_are_logged_once(box):
    sp = S.Speaker(play=lambda rate: ["/nonexistent/program"], log=box.logs.append)
    sp.beep("done")
    sp.beep("error")
    assert sp.procs == [] and len(box.logs) == 1
    assert box.logs[0].startswith("speech output unavailable: FileNotFoundError")


def test_piper_dying_is_harmless(box, monkeypatch):
    monkeypatch.setenv("FAKE_PIPER", "die")
    box.sp.say("hello")
    box.wait()                                                             # no exception, no hang


@pytest.mark.parametrize("text,want", [
    ("[dry-run] Volume down.", "Dry run. Volume down."),
    ("line one\nline two", "line one line two"),           # one line: Piper reads line by line
    ("a\x00b\x1bc\x7fd", "a b c d"),
    ("  spaced   out  ", "spaced out"),
    ("", ""),
    (None, "None"),
])
def test_speakable(text, want):
    assert S.speakable(text) == want


def test_speakable_cuts_long_text_at_a_word():
    assert S.speakable("abc " * 100) == " ".join(["abc"] * 75) + "."       # 299 chars + "."
    assert S.speakable("abcdefg " * 100) == " ".join(["abcdefg"] * 37) + "."   # cut inside a word: drop it
    exact = "x" * S.MAX_CHARS
    assert S.speakable(exact) == exact                                    # exactly the limit: untouched


def test_empty_text_is_not_spoken(box):
    box.sp.say("  \n ")
    assert box.sp.procs == [] and not box.heard.exists()


def test_tones_are_short_quiet_and_click_free():
    for kind, samples in S.BEEPS.items():
        a = array.array("h", samples)
        assert 0.1 <= len(a) / S.BEEP_RATE <= 0.2, kind
        assert max(abs(x) for x in a) <= 0.3 * 32767 and a[0] == 0 and a[-1] == 0, kind
    assert len(S.tone([(440, 0.1)])) == 2 * 2205


def test_tone_fades_in_and_out_and_has_the_right_pitch():
    a = array.array("h", S.tone([(441, 0.1)], rate=22050))
    n, fade, full = len(a), 110, 0.3 * 32767                               # 5 ms fade = 110 samples
    assert all(abs(a[i]) <= full * i / fade + 1 for i in range(fade))      # fade in
    assert all(abs(a[n - 1 - i]) <= full * i / fade + 1 for i in range(fade))   # fade out
    assert 0.99 * full <= max(abs(x) for x in a) <= full                   # full volume in between
    crossings = sum(1 for x, y in zip(a, a[1:]) if (x < 0) != (y < 0))
    assert abs(crossings - 2 * 441 * 0.1) <= 2                             # 441 Hz: 88 sign changes


def test_commands_are_exactly_these():
    assert S.piper_argv() == [S.PIPER_PY, "-m", "piper", "-m", S.VOICE, "--output-raw"]
    assert S.play_argv(22050) == ["pw-play", "--raw", "--rate", "22050", "--channels", "1",
                                  "--format", "s16", "-"]


# ---- the REAL Piper into the FAKE pw-play (opt-in; no sound) ----------------------------------
@pytest.mark.skipif(os.environ.get("LINKV_GPU_TESTS") != "1", reason="real model test: set LINKV_GPU_TESTS=1")
def test_real_piper_makes_about_a_second_of_audio(box):
    if not os.path.exists(S.PIPER_PY):
        pytest.skip("piper-venv not installed")
    sp = S.Speaker(play=fake_play, log=box.logs.append)
    sp.say("Volume down.")
    for _ in range(300):
        if not sp.playing():
            break
        time.sleep(0.02)
    seconds = int(box.played.read_text().split()[0]) / 2 / S.VOICE_RATE
    assert 0.5 < seconds < 3 and box.logs == []
    assert sorted(os.listdir(box.dir)) == ["played"]                       # Piper wrote no output.wav


# ---- linkv speak ------------------------------------------------------------------------------
def test_cli_speak_waits_until_said(box, monkeypatch, tmp_path):
    from linkv import cli
    monkeypatch.setattr(S, "PIPER_PY", __file__)                          # "installed"
    monkeypatch.setattr(S, "VOICE", __file__)
    monkeypatch.setenv("FAKE_PLAY", "slow")
    assert cli.speak("hello there", speaker=box.sp) == 0
    assert box.played.read_text() == f"{2 * len(b'hello there\n')} 22050\n"   # finished, not cut


def test_cli_speak_without_piper_says_what_is_missing(monkeypatch, capsys):
    from linkv import cli
    monkeypatch.setattr(S, "PIPER_PY", "/nonexistent/piper")
    assert cli.main(["speak", "hello"]) == 1
    assert "/nonexistent/piper is missing" in capsys.readouterr().err
