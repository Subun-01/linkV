"""Tests for linkv/daemon.py and the CLI commands that talk to it.

A REAL daemon socket in a temp dir, with a fake executor: we test the wire, the modes and the
safety rules, but nothing on the PC changes.
"""

import asyncio
import json
import os
import shutil
import socket
import stat
import tempfile
import threading
from types import SimpleNamespace

import pytest

from linkv import cli, daemon, linkone, policy


@pytest.fixture
def runtime(monkeypatch):
    root = tempfile.mkdtemp(prefix="lvd")          # short path: AF_UNIX paths max ~100 chars
    monkeypatch.setenv("XDG_RUNTIME_DIR", root)
    yield root
    shutil.rmtree(root, ignore_errors=True)


@pytest.fixture
def server(runtime):
    path = os.path.join(runtime, "linkv", "control.sock")
    ran = []
    gate = policy.Gate(lambda tool, args: ran.append((tool, args)) or f"did {tool}", macros=lambda: {})
    loop = asyncio.new_event_loop()
    srv = loop.run_until_complete(daemon.start(gate, path))
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    yield SimpleNamespace(path=path, ran=ran, gate=gate, loop=loop)
    loop.call_soon_threadsafe(srv.close)
    loop.call_soon_threadsafe(loop.stop)
    thread.join(2)


def send(path, req):
    return linkone.request(req, path)


def raw(path, data, shut=True):
    """Send bytes as they are (garbage, no newline, ...) and return the reply line."""
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(5)
    s.connect(path)
    s.sendall(data)
    if shut:
        s.shutdown(socket.SHUT_WR)                 # "I am done sending"
    reply = s.makefile("rb").readline()
    s.close()
    return json.loads(reply)


# ---- the wire -------------------------------------------------------------------------------
def test_call_runs_a_safe_tool(server):
    assert send(server.path, {"cmd": "call", "tool": "volume", "args": {"action": "down"}})["text"] == "did volume"
    assert server.ran == [("volume", {"action": "down"})]


def test_confirm_flow_over_the_socket(server):
    assert send(server.path, {"cmd": "call", "tool": "suspend"})["status"] == "confirm"
    assert send(server.path, {"cmd": "ping"})["pending"] == "suspend"
    assert server.ran == []
    assert send(server.path, {"cmd": "confirm"})["status"] == "done"
    assert server.ran == [("suspend", {})]


def test_cancel_over_the_socket(server):
    send(server.path, {"cmd": "call", "tool": "reboot"})
    assert send(server.path, {"cmd": "cancel"})["status"] == "cancelled"
    assert send(server.path, {"cmd": "confirm"})["ok"] is False and server.ran == []


@pytest.mark.parametrize("data", [b"not json\n", b"[1]\n", b'{"cmd":"rm"}\n', b'{"cmd":"call","tool":5}\n',
                                  b'{"cmd":"call"}\n', b"\xff\xfe\n", b'{"cmd":"call","tool":"x"', b"x" * 5000 + b"\n"])
def test_bad_requests_get_an_error_and_run_nothing(server, data):
    assert raw(server.path, data)["ok"] is False
    assert server.ran == []


def test_daemon_survives_bad_requests(server):
    raw(server.path, b"garbage\n")
    assert send(server.path, {"cmd": "ping"})["ok"] is True


# ---- files and modes ------------------------------------------------------------------------
def test_socket_and_dir_are_private(server):
    assert stat.S_IMODE(os.stat(server.path).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(os.path.dirname(server.path)).st_mode) == 0o700


def test_second_daemon_refuses_and_leaves_the_first_alone(server):
    with pytest.raises(SystemExit, match="already running"):
        asyncio.run(daemon.start(server.gate, server.path))
    assert send(server.path, {"cmd": "ping"})["ok"] is True       # the first still answers


def test_stale_socket_file_is_replaced(runtime):
    path = os.path.join(runtime, "linkv", "control.sock")
    os.makedirs(os.path.dirname(path), mode=0o700)
    s = socket.socket(socket.AF_UNIX)
    s.bind(path)
    s.close()                                                   # file left behind, nobody listens

    async def go():
        srv = await daemon.start(policy.Gate(lambda t, a: "x", macros=lambda: {}), path)
        srv.close()
    asyncio.run(go())


def test_dir_open_to_others_is_refused(runtime):
    folder = os.path.join(runtime, "linkv")
    os.makedirs(folder)
    os.chmod(folder, 0o755)
    with pytest.raises(SystemExit, match="0700"):
        asyncio.run(daemon.start(None, os.path.join(folder, "control.sock")))


# ---- handle(): logic without sockets ---------------------------------------------------------
def test_audit_log_never_contains_args(capsys):
    gate = policy.Gate(lambda t, a: a["reply"], macros=lambda: {})
    daemon.handle(gate, {"cmd": "call", "tool": "chat", "args": {"reply": "my secret diary"}})
    err = capsys.readouterr().err
    assert "chat" in err and "secret" not in err


# ---- CLI --------------------------------------------------------------------------------------
def test_cli_call_and_confirm(server, capsys):
    assert cli.main(["call", "volume", "action=set", "value=30"]) == 0
    assert server.ran == [("volume", {"action": "set", "value": 30})]
    assert cli.main(["call", "poweroff"]) == 0
    assert "Confirm poweroff" in capsys.readouterr().out
    assert cli.main(["confirm"]) == 0
    assert server.ran[-1] == ("poweroff", {})


def test_cli_refusal_exits_1(server):
    assert cli.main(["call", "volume", "action=louder"]) == 1


def test_cli_without_daemon_exits_2(runtime, capsys):
    assert cli.main(["call", "lock"]) == 2
    assert "linkv daemon" in capsys.readouterr().err


def test_cli_bad_key_value():
    with pytest.raises(SystemExit):
        cli.parse_args(["novalue"])


# ---- stopping (found on the real PC: a background daemon ignored Ctrl+C) ---------------------
@pytest.mark.parametrize("sig", ["INT", "TERM"])
def test_daemon_stops_cleanly_on_signal_and_removes_its_socket(runtime, sig):
    import signal
    import subprocess
    import sys
    import time
    path = os.path.join(runtime, "linkv", "control.sock")
    # start_new_session + SIG_IGN for SIGINT: the same situation as `linkv daemon &` from a script
    p = subprocess.Popen([sys.executable, "-c", "import signal; signal.signal(signal.SIGINT, signal.SIG_IGN); "
                          "from linkv import daemon; daemon.main()"], stderr=subprocess.PIPE, text=True)
    for _ in range(100):
        if os.path.exists(path):
            break
        time.sleep(0.05)
    assert send(path, {"cmd": "ping"})["ok"]
    p.send_signal(getattr(signal, "SIG" + sig))
    assert p.wait(timeout=5) == 0
    assert "stopped" in p.stderr.read()
    assert not os.path.exists(path)
