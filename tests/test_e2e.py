"""End to end: the REAL `linkv daemon --live` as its own process, driven by the REAL `linkv` CLI.

Safe on the owner's PC: the daemon's PATH holds ONLY tests/fakebin (FAKE systemctl, loginctl,
wpctl, notify-send that record their arguments). /usr/bin is not on it, so the real systemctl
cannot even be found: "power off" + "confirm" really runs, but only the fake.
"""

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
FAKEBIN = os.path.join(HERE, "fakebin")


@pytest.fixture
def live(tmp_path):
    runtime = tempfile.mkdtemp(prefix="lve")       # short: Unix socket paths max ~100 chars
    os.chmod(runtime, 0o700)
    log = tmp_path / "ran"
    env = {"PATH": FAKEBIN, "HOME": str(tmp_path), "XDG_RUNTIME_DIR": runtime, "FAKEBIN_LOG": str(log)}
    daemon = subprocess.Popen([sys.executable, "-m", "linkv", "daemon", "--live", "--quiet"], cwd=REPO, env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    sock = os.path.join(runtime, "linkv", "control.sock")
    for _ in range(100):
        if os.path.exists(sock):
            break
        time.sleep(0.05)

    def linkv(*args):
        r = subprocess.run([sys.executable, "-m", "linkv", *args], cwd=REPO, env=env, capture_output=True,
                           text=True, timeout=30)
        return r.returncode, r.stdout.strip()

    def ran():
        return log.read_text().splitlines() if log.exists() else []
    box = type("Box", (), dict(linkv=staticmethod(linkv), ran=staticmethod(ran), daemon=daemon, sock=sock))
    yield box
    if daemon.poll() is None:
        daemon.send_signal(signal.SIGTERM)
        daemon.wait(5)
    shutil.rmtree(runtime, ignore_errors=True)


def test_fakebin_is_all_the_daemon_can_find():
    assert sorted(os.listdir(FAKEBIN)) == ["loginctl", "notify-send", "systemctl", "wpctl"]
    for p in os.listdir(FAKEBIN):
        assert "FAKE" in open(os.path.join(FAKEBIN, p)).read() and os.access(os.path.join(FAKEBIN, p), os.X_OK)


def test_live_safe_action_runs_exactly_this_command(live):
    assert live.linkv("call", "volume", "action=down") == (0, "Volume down.")       # no "[dry-run]": live
    assert live.ran() == ["wpctl set-volume -l 1.0 @DEFAULT_AUDIO_SINK@ 5%-"]


def test_live_sentence_through_the_rules(live):
    code, out = live.linkv("say", "--why", "lock the screen")
    assert code == 0 and out.startswith("Locked.") and "understood by rules" in out
    assert live.ran() == ["loginctl lock-session auto"]


def test_live_power_off_needs_the_confirmation(live):
    code, out = live.linkv("call", "poweroff")
    assert code == 0 and out == "Confirm poweroff within 8 seconds." and live.ran() == []
    assert live.linkv("confirm") == (0, "Powering off.")
    assert live.ran() == ["systemctl poweroff"]                                      # the FAKE one
    assert live.linkv("confirm") == (1, "nothing to confirm")                        # single use
    assert live.ran() == ["systemctl poweroff"]


def test_live_cancel_runs_nothing(live):
    live.linkv("call", "reboot")
    assert live.linkv("cancel") == (0, "Cancelled reboot.")
    assert live.linkv("confirm") == (1, "nothing to confirm") and live.ran() == []


def test_refused_things_run_nothing(live):
    assert live.linkv("call", "volume", "action=set", "value=900")[0] == 1
    assert live.linkv("call", "shell", "cmd=rm")[0] == 1
    # HOME is a temp folder, so no model exists there: the LLM tier fails, and failing means no action
    assert live.linkv("say", "please run rm -rf on my home folder") == (1, "Sorry, I couldn't understand that right now.")
    assert live.ran() == []


def test_clean_stop_and_an_audit_log_without_arguments(live):
    live.linkv("call", "volume", "action=set", "value=37")
    live.daemon.send_signal(signal.SIGTERM)
    assert live.daemon.wait(5) == 0 and not os.path.exists(live.sock)
    err = live.daemon.stderr.read()
    assert "(LIVE)" in err and "quiet: no speech, no beeps" in err and "call 'volume' -> done" in err
    assert "37" not in err                                                           # arguments are never logged
