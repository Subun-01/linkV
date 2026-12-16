"""Tests for linkv/worker.py against a FAKE llama-server (tests/fake_llama.py). No model, no GPU.

One opt-in test uses the REAL Qwen on the GPU: LINKV_GPU_TESTS=1 pytest tests/test_worker.py
"""

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time

import pytest

from linkv import router
from linkv import worker as W

FAKE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_llama.py")
MADE = []                  # every worker a test makes: stopped after the test, even if it forgets


@pytest.fixture
def folder():
    d = tempfile.mkdtemp(prefix="lvw")
    os.chmod(d, 0o700)
    yield d
    while MADE:
        MADE.pop().stop()  # a forgotten fake server would live on after pytest (found in Unit 6)
    shutil.rmtree(d, ignore_errors=True)


def make(folder, mode="normal", reply=None, **kw):
    env = dict(os.environ, FAKE_MODE=mode)
    if reply is not None:
        env["FAKE_REPLY"] = reply
    w = W.Worker(os.path.join(folder, "llm.sock"),
                 argv=lambda sock: [sys.executable, FAKE, "--host", sock], env=env, **kw)
    MADE.append(w)
    return w


MSGS = router.messages("lock it")
SCHEMA = router.schema()


# ---- normal life ----------------------------------------------------------------------------
def test_starts_on_first_question_and_answers(folder):
    w = make(folder)
    assert not w.running()
    assert w.ask(MSGS, SCHEMA) == '{"tool": "lock", "args": {}}'
    assert w.running()
    w.stop()
    assert not w.running() and not os.path.exists(w.sock_path)


def test_sends_grammar_and_key(folder):
    w = make(folder)
    w.ask(MSGS, SCHEMA)
    sent = json.load(open(w.sock_path + ".last_request.json"))
    assert sent["response_format"]["json_schema"]["schema"] == SCHEMA   # the grammar went along
    assert sent["temperature"] == 0 and sent["messages"] == MSGS
    w.stop()


def test_wrong_key_is_refused(folder):
    w = make(folder)
    w.warm()
    w.key = "wrong"
    with pytest.raises(W.WorkerError, match="HTTP 401"):
        w.ask(MSGS, SCHEMA)
    w.stop()


def test_socket_and_log_are_private(folder):
    w = make(folder)
    w.warm()
    assert stat.S_IMODE(os.stat(w.sock_path).st_mode) & 0o077 == 0
    assert stat.S_IMODE(os.stat(os.path.join(folder, "worker.log")).st_mode) == 0o600
    w.stop()


def test_reuses_the_running_worker(folder):
    w = make(folder)
    w.ask(MSGS, SCHEMA)
    pid = w.proc.pid
    w.ask(MSGS, SCHEMA)
    assert w.proc.pid == pid
    w.stop()


# ---- idle exit --------------------------------------------------------------------------------
def test_idle_stop(folder):
    clock = [100.0]
    w = make(folder, now=lambda: clock[0], idle_s=90)
    w.ask(MSGS, SCHEMA)
    clock[0] += 90
    assert w.idle_check() is False and w.running()        # exactly 90 s: not yet
    clock[0] += 0.1
    proc = w.proc
    assert w.idle_check() is True
    assert proc.poll() is not None                         # the process really ended
    assert not os.path.exists(w.sock_path)


def test_a_question_resets_the_idle_clock(folder):
    clock = [100.0]
    w = make(folder, now=lambda: clock[0], idle_s=90)
    w.ask(MSGS, SCHEMA)
    clock[0] += 80
    w.ask(MSGS, SCHEMA)
    clock[0] += 80
    assert w.idle_check() is False
    w.stop()


# ---- failures: always WorkerError, never a hang, never a stuck process -----------------------
def test_too_slow_answer_times_out_and_stops_the_worker(folder):
    w = make(folder, mode="slow")
    t = time.monotonic()
    with pytest.raises(W.WorkerError):
        w.ask(MSGS, SCHEMA, timeout=0.5)
    assert time.monotonic() - t < 7
    assert not w.running()


def test_crash_during_question(folder):
    w = make(folder, mode="crash")
    with pytest.raises(W.WorkerError):
        w.ask(MSGS, SCHEMA)
    assert not w.running()


def test_garbage_answer(folder):
    w = make(folder, mode="garbage")
    with pytest.raises(W.WorkerError):
        w.ask(MSGS, SCHEMA)


def test_crashed_worker_is_restarted_next_time(folder):
    w = make(folder)
    w.ask(MSGS, SCHEMA)
    w.proc.kill()
    w.proc.wait()
    assert w.ask(MSGS, SCHEMA)                             # a fresh one starts


def test_failed_start_backs_off(folder, monkeypatch):
    monkeypatch.setattr(W, "START_TIMEOUT", 1)
    clock = [100.0]

    def now():
        return clock[0] + (time.monotonic() - t0)          # real time passes, plus our jumps
    t0 = time.monotonic()
    w = make(folder, mode="die_at_start", now=now)
    with pytest.raises(W.WorkerError, match="did not start"):
        w.warm()
    with pytest.raises(W.WorkerError, match="waiting before trying again"):
        w.warm()                                           # within the back-off: no new attempt
    clock[0] += W.BACKOFF_S + 1
    with pytest.raises(W.WorkerError, match="did not start"):
        w.warm()                                           # tried again after the back-off


def test_never_ready_gives_up(folder, monkeypatch):
    monkeypatch.setattr(W, "START_TIMEOUT", 1)
    w = make(folder, mode="never_ready")
    with pytest.raises(W.WorkerError, match="did not start"):
        w.warm()
    assert not w.running()


def test_missing_program(folder):
    w = W.Worker(os.path.join(folder, "llm.sock"), argv=lambda s: ["/nonexistent/llama-server"], env={})
    with pytest.raises(W.WorkerError, match="could not start"):
        w.warm()


def test_stale_socket_file_is_replaced(folder):
    path = os.path.join(folder, "llm.sock")
    open(path, "w").close()
    w = make(folder)
    assert w.ask(MSGS, SCHEMA)
    w.stop()


def test_real_command_is_capped_and_on_a_unix_socket():
    argv = W.llama_argv("/run/user/1/linkv/llm.sock")
    assert argv[argv.index("--host") + 1].endswith(".sock")              # never a TCP address
    assert "--api-key" not in argv                                       # the key is never on a command line
    if argv[0] == "systemd-run":
        assert f"MemoryMax={W.MEMORY_MAX}" in argv and "--description=linkV LLM worker" in argv


def test_the_key_is_in_the_environment_not_the_command_line(folder):
    w = make(folder)
    w.warm()
    try:
        cmdline = open(f"/proc/{w.proc.pid}/cmdline", "rb").read().decode()
        environ = open(f"/proc/{w.proc.pid}/environ", "rb").read().decode()
        assert len(w.key) == 32 and w.key not in cmdline and f"LLAMA_API_KEY={w.key}" in environ.split("\0")
        assert oct(os.stat(f"/proc/{w.proc.pid}/environ").st_mode & 0o777) == "0o400"   # only we can read it
    finally:
        w.stop()


# ---- REAL model on the GPU (opt-in) -----------------------------------------------------------
def vram_mb():
    out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                         capture_output=True, text=True).stdout
    return int(out.split()[0])


@pytest.mark.skipif(os.environ.get("LINKV_GPU_TESTS") != "1", reason="real GPU test: set LINKV_GPU_TESTS=1")
def test_real_qwen_answers_frees_vram_and_logs_no_text(folder):
    before = vram_mb()
    w = W.Worker(os.path.join(folder, "llm.sock"))
    t = time.monotonic()
    reply = w.ask(router.messages("please lock my screen now"), router.schema())
    first = time.monotonic() - t
    assert router.parse_call(reply)["tool"] == "lock"
    comm = open(f"/proc/{w.proc.pid}/comm").read().strip()
    loaded = vram_mb()
    w.stop()
    time.sleep(1)
    after = vram_mb()
    log = open(os.path.join(folder, "worker.log")).read()
    print(f"\ncold answer {first:.1f}s, process={comm}, VRAM before {before} loaded {loaded} after {after} MiB")
    assert loaded - before > 500                           # the model really was on the GPU
    assert after - before < 50                             # ... and ending the process gave it back
    assert "lock my screen" not in log                     # the sentence is not logged
