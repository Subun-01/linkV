"""Tests for linkv/tools.py: the exact commands each tool builds. A fake Runner records them; nothing runs."""

import os

import pytest

from linkv import tools as T


class FakeRunner:
    """Records argv instead of running. `outputs` answers read-only queries (effect=False)."""
    def __init__(self, outputs=None):
        self.calls, self.spawned, self.outputs = [], [], outputs or {}

    def run(self, argv, effect=True):
        self.calls.append(argv)
        return self.outputs.get(argv[0], "")

    def spawn(self, argv):
        self.spawned.append(argv)


def call(tool, args, runner):
    return T.TOOLS[tool]["run"](args, runner)


# ---- commands built ---------------------------------------------------------------------------
@pytest.mark.parametrize("args,argv", [
    ({"action": "up"}, ["wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", "5%+"]),
    ({"action": "down"}, ["wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", "5%-"]),
    ({"action": "set", "value": 30}, ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "30%"]),
    ({"action": "mute"}, ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle"]),
])
def test_volume_argv(args, argv):
    r = FakeRunner()
    call("volume", args, r)
    assert r.calls == [argv]


def test_media_finds_a_player_and_calls_it():
    r = FakeRunner({"busctl": "org.freedesktop.Notifications 1 x\norg.mpris.MediaPlayer2.chromium.instance9 2 y\n"})
    assert call("media", {"action": "next"}, r) == "Next track."
    assert r.calls[-1] == ["busctl", "--user", "call", "org.mpris.MediaPlayer2.chromium.instance9",
                           "/org/mpris/MediaPlayer2", "org.mpris.MediaPlayer2.Player", "Next"]


def test_media_without_player():
    with pytest.raises(T.ToolError, match="No media player"):
        call("media", {"action": "play_pause"}, FakeRunner({"busctl": "org.freedesktop.DBus 1\n"}))


def test_lock_argv():
    r = FakeRunner()
    call("lock", {}, r)
    assert r.calls == [["loginctl", "lock-session", "auto"]]


@pytest.mark.parametrize("tool", ["suspend", "poweroff", "reboot"])
def test_power_kill_switch_off_means_never(tool, capsys, monkeypatch):
    monkeypatch.setattr(T, "POWER_LIVE", False)
    r = FakeRunner()
    call(tool, {}, r)
    assert r.calls == []
    assert "POWER_LIVE is off" in capsys.readouterr().out


@pytest.mark.parametrize("tool", ["suspend", "poweroff", "reboot"])
def test_power_argv(tool):
    assert T.POWER_LIVE is True                            # live since Unit 6 (behind confirm)
    r = FakeRunner()                                       # FAKE: records, runs nothing
    call(tool, {}, r)
    assert r.calls == [["systemctl", tool]]


def test_chat_only_echoes_text():
    r = FakeRunner()
    assert call("chat", {"reply": "Paris."}, r) == "Paris." and r.calls == []


# ---- dry-run Runner -------------------------------------------------------------------------
def test_dry_run_skips_effects_but_still_reads(capsys):
    r = T.Runner(live=False)
    assert r.run(["false"]) == ""                         # an effect: skipped, so `false` cannot fail
    assert "DRY-RUN" in capsys.readouterr().out
    assert r.run(["echo", "hi"], effect=False) == "hi\n"   # read-only: really runs
    r.spawn(["xeyes"])                                     # would open a window: skipped
    assert "DRY-RUN would start" in capsys.readouterr().out


def test_live_runner_reports_failures():
    r = T.Runner(live=True)
    with pytest.raises(T.ToolError, match="exit 1"):
        r.run(["false"])
    with pytest.raises(T.ToolError, match="could not run"):
        r.run(["/nonexistent/program"])


# ---- status (real /proc and /sys, read-only) -------------------------------------------------
@pytest.mark.parametrize("what", ["ram", "cpu", "temp", "disk", "battery"])
def test_status_readers_give_a_sentence(what):
    try:
        text = call("system_status", {"what": what}, FakeRunner())
    except T.ToolError as exc:                             # e.g. no battery on a desktop PC
        pytest.skip(str(exc))
    assert text.endswith(".") and any(c.isdigit() for c in text)


def test_gpu_status_parses_nvidia_smi():
    r = FakeRunner({"nvidia-smi": "7, 11, 4096, 45\n"})
    assert call("system_status", {"what": "gpu"}, r) == "The GPU is 7 percent busy, using 11 of 4096 megabytes, at 45 degrees."


# ---- macros file ------------------------------------------------------------------------------
def write(tmp_path, text, mode=0o600):
    p = tmp_path / "macros.toml"
    p.write_text(text)
    os.chmod(p, mode)
    return str(p)


def test_macros_load(tmp_path):
    deck = T.load_macros(write(tmp_path, '[macro.term]\nargv = ["true", "--x"]\nrisk = "safe"\n[macro.ed]\nargv = ["true"]\n'))
    assert deck["term"] == {"argv": ["/usr/bin/true", "--x"], "risk": "safe"}   # program resolved to a full path
    assert deck["ed"]["risk"] == "confirm"                                       # default is the careful one


def test_no_file_means_no_macros(tmp_path):
    assert T.load_macros(str(tmp_path / "missing.toml")) == {}


@pytest.mark.parametrize("text", [
    '[macro.term]\nargv = "gnome-terminal --x"\n',          # a string would need a shell to split: refused
    '[macro.term]\nargv = []\n',
    '[macro.term]\nargv = ["true", 5]\n',
    '[macro.term]\nargv = ["true", ""]\n',
    '[macro.term]\nargv = ["no-such-program-xyz"]\n',
    '[macro.Term]\nargv = ["true"]\n',                    # uppercase name
    '[macro."a b"]\nargv = ["true"]\n',
    '[macro.term]\nargv = ["true"]\nrisk = "yolo"\n',
    '[macro.term]\nargv = ["true"]\nshell = true\n',      # unknown key
    '[other]\nx = 1\n',
    'not toml [[[',
])
def test_any_bad_entry_disables_the_whole_file(tmp_path, text):
    with pytest.raises(T.ToolError):
        T.load_macros(write(tmp_path, text))


@pytest.mark.parametrize("mode", [0o620, 0o602, 0o666])
def test_file_writable_by_others_is_refused(tmp_path, mode):
    with pytest.raises(T.ToolError, match="not writable by others"):
        T.load_macros(write(tmp_path, '[macro.term]\nargv = ["true"]\n', mode))


def test_readable_by_others_is_fine(tmp_path):
    assert "term" in T.load_macros(write(tmp_path, '[macro.term]\nargv = ["true"]\n', 0o644))


def test_macro_tool_spawns_resolved_argv(tmp_path, monkeypatch):
    path = write(tmp_path, '[macro.term]\nargv = ["true", "-a"]\n')
    monkeypatch.setattr(T, "macros_path", lambda: path)
    r = FakeRunner()
    assert call("macro", {"name": "term"}, r) == "Started term."
    assert r.spawned == [["/usr/bin/true", "-a"]]


# ---- honest replies: "[dry-run]" whenever nothing really happened -----------------------------
@pytest.mark.parametrize("live,tool,args,dry", [
    (False, "volume", {"action": "up"}, True),
    (True, "volume", {"action": "up"}, False),
    (False, "system_status", {"what": "ram"}, False),      # read-only: it really happened
    (True, "poweroff", {}, False),                          # FAKE runner: nothing really runs
    (False, "poweroff", {}, True),
    (False, "chat", {"reply": "Hi."}, False),
])
def test_dry_run_label(live, tool, args, dry):
    r = FakeRunner()
    r.live = live
    text = T.make_execute(r)(tool, args)
    assert text.startswith("[dry-run] ") is dry


def test_power_kill_switch_off_is_labelled_dry_run(monkeypatch):
    monkeypatch.setattr(T, "POWER_LIVE", False)
    r = FakeRunner()
    r.live = True
    assert T.make_execute(r)("poweroff", {}) == "[dry-run] Powering off." and r.calls == []


def test_the_test_suite_cannot_power_off_this_pc():
    """tests/conftest.py refuses real power/lock/logout commands. --dry-run: harmless even if it failed."""
    import subprocess
    with pytest.raises(AssertionError, match="REAL POWER"):
        subprocess.run(["systemctl", "--dry-run", "poweroff"])
    with pytest.raises(AssertionError, match="REAL POWER"):
        T.Runner(live=True).run(["/usr/bin/systemctl", "--dry-run", "reboot"])
    for argv in (["shutdown", "--help"], ["loginctl", "--help", "lock-session"], ["gnome-session-quit", "--help"]):
        with pytest.raises(AssertionError, match="REAL POWER"):
            subprocess.run(argv)
    assert subprocess.run(["busctl", "--version"], capture_output=True).returncode == 0   # others still run
