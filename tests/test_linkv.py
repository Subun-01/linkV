"""All linkV tests. They use a FAKE linkONE (below), never the real one."""

import json
import os
import shutil
import socket
import tempfile
import threading
import time

import pytest

from linkv import cli, linkone

# ---- FAKE linkONE: a tiny control socket in a temp dir ---------------------------------------
# Real replies captured from linkONE 0.13.1 (pid, IP, ids replaced). The fake must keep this shape.
REAL_STATUS = {"ok": True, "version": "0.13.1", "pid": 1234, "port": 8765, "engine": True,
               "sessions": 0, "devices": 1, "pairing_open": False, "urls": ["https://192.0.2.10:8765/"]}
REAL_DEVICES = {"ok": True, "devices": [{"id": "abcd", "name": "Phone", "created": 1700000000, "connected": False}]}


@pytest.fixture
def runtime(monkeypatch):
    """Private fake $XDG_RUNTIME_DIR (short path: AF_UNIX paths are limited to ~100 chars)."""
    root = tempfile.mkdtemp(prefix="lv")
    os.mkdir(os.path.join(root, "linkone"), 0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", root)
    yield root
    shutil.rmtree(root, ignore_errors=True)


@pytest.fixture
def path(runtime):
    return os.path.join(runtime, "linkone", "control.sock")


@pytest.fixture
def fake(path):
    """fake(version=..., engine=..., behaviour=..., raw=..., mode=...) starts a fake linkONE.

    behaviour: normal | raw (send `raw` as is) | hang (never answer) | close (no answer)
               | drip (one byte at a time forever) | big (far too much data)
    """
    servers = []

    def start(version="0.13.1", engine=True, behaviour="normal", raw=b"", mode=0o600):
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(path)
        os.chmod(path, mode)
        srv.listen(4)
        srv.settimeout(0.05)
        stop = threading.Event()
        seen = []          # the raw requests the fake received

        def answer(line):
            cmd = json.loads(line).get("cmd")
            if cmd == "status":
                return dict(REAL_STATUS, version=version, engine=engine)
            if cmd == "devices":
                return REAL_DEVICES
            return {"ok": False, "error": "unknown command"}

        def serve(conn):
            with conn:
                conn.settimeout(1)
                data = b""
                while b"\n" not in data:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    data += chunk
                if not data:
                    return               # client left without asking (e.g. refused to trust us)
                seen.append(data)
                try:
                    if behaviour == "normal":
                        conn.sendall(json.dumps(answer(data)).encode() + b"\n")
                    elif behaviour == "raw":
                        conn.sendall(raw)
                    elif behaviour == "hang":
                        stop.wait(5)
                    elif behaviour == "drip":
                        while not stop.is_set():
                            conn.sendall(b"x")
                            time.sleep(0.05)
                    elif behaviour == "big":
                        conn.sendall(b"a" * 256 * 1024)
                except OSError:
                    pass

        def loop():
            while not stop.is_set():
                try:
                    conn, _ = srv.accept()
                except OSError:
                    continue
                threading.Thread(target=serve, args=(conn,), daemon=True).start()

        threading.Thread(target=loop, daemon=True).start()
        servers.append((srv, stop))
        return seen

    yield start
    for srv, stop in servers:
        stop.set()
        srv.close()


# ---- the happy path --------------------------------------------------------------------------
def test_ok_and_info(fake, path):
    fake()
    r = linkone.check(path)
    assert r.status == "ok" and r.usable and r.version == "0.13.1"
    assert r.info["port"] == 8765 and r.info["urls"] == ["https://192.0.2.10:8765/"]


def test_we_send_exactly_the_documented_request(fake, path):
    seen = fake()
    linkone.check(path)
    assert seen == [b'{"cmd":"status"}\n']


def test_devices(fake, path):
    fake()
    reply = linkone.request({"cmd": "devices"}, path)
    assert reply["devices"][0]["connected"] is False


def test_fake_has_the_shape_of_real_linkone(fake, path):
    """Stops the FAKE drifting from reality (e.g. `created` is an int, not a string)."""
    def shape(x):
        if isinstance(x, dict):
            return {k: shape(v) for k, v in x.items()}
        return [shape(x[0])] if isinstance(x, list) and x else type(x).__name__
    fake()
    assert shape(linkone.request({"cmd": "status"}, path)) == shape(REAL_STATUS)
    assert shape(linkone.request({"cmd": "devices"}, path)) == shape(REAL_DEVICES)


# ---- version policy --------------------------------------------------------------------------
@pytest.mark.parametrize("version,status", [
    ("0.6.0", "ok"), ("0.10.0", "ok"),            # 0.10.0 is NEWER than 0.6.0 (number compare)
    ("1.0.0", "ok"), ("0.13.1-dev", "ok"), ("0.5.9", "too_old"),
])
def test_version_policy(fake, path, version, status):
    fake(version=version)
    assert linkone.check(path).status == status


def test_engine_down_is_still_usable(fake, path):
    fake(engine=False)
    r = linkone.check(path)
    assert r.status == "engine_down" and r.usable


# ---- linkONE absent or broken: never raises ---------------------------------------------------
def test_missing_socket(path):
    assert linkone.check(path).status == "missing"


def test_stale_socket_file_without_listener(path):
    s = socket.socket(socket.AF_UNIX)
    s.bind(path)
    os.chmod(path, 0o600)
    s.close()                                      # file stays, nobody listens
    assert linkone.check(path).status == "missing"


def test_no_runtime_dir(monkeypatch):
    monkeypatch.delenv("XDG_RUNTIME_DIR")
    assert linkone.check().status == "missing"


@pytest.mark.parametrize("raw", [
    b"", b"\n", b"not json\n", b"[1,2]\n", b'{"version":"0.13.1"}\n', b'{"ok":"yes"}\n',
    b'{"ok":false,"error":"x"}\n', b'{"ok":false,"version":"0.13.1","engine":true}\n', b'{"ok":true}\n', b'{"ok":true,"version":7,"engine":true}\n',
    b'{"ok":true,"version":"abc","engine":true}\n', b'{"ok":true,"version":"0.13.1"}\n',
    b'{"ok":true,"version":"0.13.1","engine":"yes"}\n', b"\xff\xfe\n",
])
def test_bad_replies_become_bad_reply(fake, path, raw):
    fake(behaviour="raw", raw=raw)
    assert linkone.check(path).status == "bad_reply"


def test_reply_without_newline_is_accepted(fake, path):
    fake(behaviour="raw", raw=json.dumps(REAL_STATUS).encode())   # peer closes instead of "\n"
    assert linkone.check(path).status == "ok"


def test_close_without_reply(fake, path):
    fake(behaviour="close")
    assert linkone.check(path).status == "bad_reply"


def test_oversize_reply_is_cut_off(fake, path):
    fake(behaviour="big")
    with pytest.raises(linkone.LinkOneError, match="too large"):
        linkone.request({"cmd": "status"}, path)


def test_hang_times_out(fake, path):
    fake(behaviour="hang")
    t = time.monotonic()
    with pytest.raises(linkone.LinkOneError) as e:
        linkone.request({"cmd": "status"}, path, timeout=0.3)
    assert e.value.kind == "missing" and time.monotonic() - t < 1.5


def test_slow_drip_cannot_extend_the_deadline(fake, path):
    fake(behaviour="drip")
    t = time.monotonic()
    with pytest.raises(linkone.LinkOneError):
        linkone.request({"cmd": "status"}, path, timeout=0.5)
    assert time.monotonic() - t < 1.5


# ---- trust checks (security) ------------------------------------------------------------------
@pytest.mark.parametrize("mode", [0o666, 0o660, 0o606])
def test_socket_open_to_others_is_untrusted(fake, path, mode):
    fake(mode=mode)
    assert linkone.check(path).status == "untrusted"


def test_regular_file_is_untrusted(path):
    open(path, "w").close()
    os.chmod(path, 0o600)
    assert linkone.check(path).status == "untrusted"


def test_foreign_owner_is_untrusted(fake, path, monkeypatch):
    fake()
    real = os.lstat

    def lstat_other_owner(p, **kw):                 # same file, but it claims another owner
        st = list(real(p, **kw))
        st[4] += 1                                  # index 4 = st_uid
        return os.stat_result(st)

    with monkeypatch.context() as m:                # patch only for this one call
        m.setattr(linkone.os, "lstat", lstat_other_owner)
        assert linkone.check(path).status == "untrusted"


def test_server_running_as_another_user_is_untrusted(fake, path, monkeypatch):
    fake()
    monkeypatch.setattr(linkone, "_peer_uid", lambda sock: os.getuid() + 1)
    assert linkone.check(path).status == "untrusted"


def test_request_size_limit(fake, path):
    fake()
    with pytest.raises(ValueError):
        linkone.request({"cmd": "x" * 4096}, path)


# ---- version parsing --------------------------------------------------------------------------
def test_parse_version():
    assert linkone.parse_version("0.13.1") == (0, 13, 1)
    assert linkone.parse_version("0.10.0") > linkone.parse_version("0.6.0")
    for bad in ("", "1.2", "v1.2.3", "abc"):
        with pytest.raises(ValueError):
            linkone.parse_version(bad)


# ---- `linkv doctor` ---------------------------------------------------------------------------
@pytest.fixture
def base_checks(monkeypatch):
    """Only the checks that do not depend on what is installed on this PC."""
    monkeypatch.setattr(cli, "CHECKS", [cli.check_python, cli.check_runtime_dir, cli.check_linkone])


def test_doctor_ok(fake, runtime, capsys, base_checks):
    fake()
    assert cli.main(["doctor"]) == 0
    assert "linkONE 0.13.1 is running" in capsys.readouterr().out


def test_doctor_without_linkone_still_exits_0(runtime, capsys, base_checks):
    assert cli.main(["doctor"]) == 0                # linkONE missing is a warning, not a failure
    assert "warn" in capsys.readouterr().out


def test_doctor_fails_without_login_session(monkeypatch, capsys, base_checks):
    monkeypatch.delenv("XDG_RUNTIME_DIR")
    assert cli.main(["doctor"]) == 1


def test_doctor_json(fake, runtime, capsys, base_checks):
    fake()
    assert cli.main(["doctor", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True and [c["name"] for c in out["checks"]] == ["python", "runtime dir", "linkONE"]


def test_doctor_lists_every_part():
    assert [c.__name__ for c in cli.CHECKS] == [
        "check_python", "check_runtime_dir", "check_programs", "check_whisper", "check_llm", "check_voice",
        "check_power", "check_daemon", "check_hotkey", "check_linkone"]


def test_missing_whisper_fails_but_missing_llm_or_voice_only_warns(monkeypatch, tmp_path):
    from linkv import audio, tts
    from linkv import worker as W
    monkeypatch.setattr(audio, "WHISPER_DIR", str(tmp_path))
    monkeypatch.setattr(W, "LLAMA_DIR", str(tmp_path))
    monkeypatch.setattr(tts, "PIPER_PY", str(tmp_path / "python"))
    name, level, msg = cli.check_whisper()
    assert level == "FAIL" and msg.startswith("the hotkey cannot understand you: ") and "whisper-cli is missing" in msg
    assert cli.check_llm()[1] == "warn" and "only the rules tier works" in cli.check_llm()[2]
    assert cli.check_voice()[1] == "warn" and "not spoken" in cli.check_voice()[2]


def test_files_all_present_is_ok(tmp_path):
    (tmp_path / "a").write_text("x")
    assert cli.check_files("x", "FAIL", [str(tmp_path / "a")], "fine", "bad") == ("x", "ok", "fine")
    assert cli.check_files("x", "FAIL", [str(tmp_path / "a"), str(tmp_path / "b")], "fine", "bad")[1] == "FAIL"


def test_missing_programs_fail(monkeypatch):
    monkeypatch.setattr(cli.shutil, "which", lambda p: None if p == "pw-record" else "/usr/bin/" + p)
    name, level, msg = cli.check_programs()
    assert level == "FAIL" and msg.startswith("missing pw-record:") and "sudo apt install" in msg


@pytest.mark.parametrize("answers,level", [
    ({"CanSuspend": 's "yes"\n', "CanPowerOff": 's "yes"\n', "CanReboot": 's "yes"\n'}, "ok"),
    ({"CanSuspend": 's "yes"\n', "CanPowerOff": 's "challenge"\n', "CanReboot": 's "yes"\n'}, "warn"),
])
def test_power_check_asks_logind_read_only(answers, level):
    seen = []

    def fake_busctl(argv):
        seen.append(argv)
        return answers[argv[-1]]
    name, got, msg = cli.check_power(fake_busctl)
    assert got == level and all(a[:2] == ["busctl", "call"] and a[-1].startswith("Can") for a in seen)
    if level == "warn":
        assert "PowerOff" in msg and "Suspend" not in msg


def test_power_check_survives_no_logind():
    def broken(argv):
        raise cli.hotkey.HotkeyError("busctl could not run")
    assert cli.check_power(broken)[1] == "warn"


def test_daemon_check(runtime):
    assert cli.check_daemon()[1] == "warn"                  # nobody listening in this temp runtime dir


def test_hotkey_check():
    def none(argv):
        return "@as []\n"
    assert cli.check_hotkey(none) == ("hotkey", "warn", "not installed: linkv hotkey install")
