"""The LLM worker: llama-server + Qwen, started on demand, stopped when idle.

Why a separate process that EXITS when idle: a GPU (CUDA) context and the model in VRAM are only
fully given back when the process ends (measured: 1415 MiB while loaded, 12 MiB after exit).
Why a Unix socket, not 127.0.0.1:PORT: a TCP port on localhost can be reached by any web page in
your browser (DNS rebinding, CSRF). A socket file inside our 0700 folder cannot.
"""

import http.client
import json
import os
import secrets
import shutil
import socket
import subprocess
import threading
import time

HOME = os.path.expanduser("~/.local/share/linkv")
LLAMA_DIR = os.path.join(HOME, "bin/llama-cuda128/llama-b13346")
CUDART_DIR = os.path.join(HOME, "bin/llama-cuda128/cudart-llama-b13346-bin-ubuntu-cuda-12.8-x64")
MODEL = os.path.join(HOME, "models/Qwen3.5-2B-Q4_K_M.gguf")
IDLE_S = 90            # stop after this long without a question
ASK_TIMEOUT = 8        # seconds for one answer; longer = give up, no action
START_TIMEOUT = 60     # seconds for the model to load
BACKOFF_S = 10         # after a failed start, wait before trying again
MEMORY_MAX = "2.5G"    # the kernel kills the worker (not your desktop) if it grows past this


class WorkerError(Exception):
    pass


def llama_argv(sock):
    """The real command: llama-server on a Unix socket, inside a memory-capped systemd scope.
    The API key is NOT here: it goes in the environment (LLAMA_API_KEY). Any user on the PC can
    read a command line (`ps`), and systemd would write it into the journal; an environment is
    private to its owner."""
    argv = [os.path.join(LLAMA_DIR, "llama-server"), "-m", MODEL, "--host", sock,
            "--device", "CUDA0", "-ngl", "99", "-c", "2048", "--parallel", "1", "--no-webui", "--jinja"]
    if shutil.which("systemd-run"):
        # --scope runs the command in THIS process tree but in its own cgroup with a memory limit.
        # --description: what the journal shows instead of the whole command line.
        argv = ["systemd-run", "--user", "--scope", "--quiet", "--description=linkV LLM worker",
                "-p", f"MemoryMax={MEMORY_MAX}"] + argv
    return argv


class UnixHTTP(http.client.HTTPConnection):
    """http.client, but over a Unix socket file instead of TCP."""

    def __init__(self, path, timeout):
        super().__init__("localhost", timeout=timeout)
        self.unix_path = path

    def connect(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        s.connect(self.unix_path)
        self.sock = s


class Worker:
    """start() / ask() / idle_check() / stop(). Thread-safe: one lock around everything."""

    def __init__(self, sock_path, argv=llama_argv, env=None, idle_s=IDLE_S, now=time.monotonic):
        self.sock_path, self.argv, self.idle_s, self.now = sock_path, argv, idle_s, now
        self.env = env if env is not None else dict(os.environ, LD_LIBRARY_PATH=f"{LLAMA_DIR}:{CUDART_DIR}")
        self.proc, self.key = None, None
        self.last_used = 0.0
        self.retry_at = 0.0
        self.lock = threading.Lock()

    # ---- public -----------------------------------------------------------------------------
    def warm(self):
        """Start now if not running (later: while you are still speaking, to hide the load time)."""
        with self.lock:
            self._ensure()

    def ask(self, messages, schema, timeout=ASK_TIMEOUT):
        """One grammar-constrained answer. Raises WorkerError on any problem (caller: no action)."""
        with self.lock:
            self._ensure()
            body = {"messages": messages, "temperature": 0, "max_tokens": 120,
                    "chat_template_kwargs": {"enable_thinking": False},
                    "response_format": {"type": "json_schema", "json_schema": {"name": "call", "schema": schema}}}
            try:
                status, data = self._post("/v1/chat/completions", body, timeout)
                if status != 200:
                    raise WorkerError(f"worker answered HTTP {status}")
                text = json.loads(data)["choices"][0]["message"]["content"]
            except (OSError, ValueError, KeyError, IndexError, TypeError, http.client.HTTPException) as exc:
                self._stop()                     # a worker that misbehaves is restarted next time
                raise WorkerError(f"no answer from the worker: {type(exc).__name__}") from None
            self.last_used = self.now()
            return text

    def idle_check(self):
        """Call every few seconds: stops the worker after idle_s without a question. -> True if stopped."""
        with self.lock:
            if self.proc and self.now() - self.last_used > self.idle_s:
                self._stop()
                return True
            return False

    def stop(self):
        with self.lock:
            self._stop()

    def running(self):
        return self.proc is not None and self.proc.poll() is None

    # ---- inside the lock ----------------------------------------------------------------------
    def _ensure(self):
        if self.running():
            return
        self.proc = None
        if self.now() < self.retry_at:
            raise WorkerError("worker failed recently, waiting before trying again")
        self._start()

    def _start(self):
        if os.path.exists(self.sock_path):
            os.unlink(self.sock_path)            # left over from a crash
        self.key = secrets.token_hex(16)         # extra lock on the door: requests need this key
        log_path = os.path.join(os.path.dirname(self.sock_path), "worker.log")
        old = os.umask(0o077)                    # the socket and log are born private
        log = open(log_path, "w")
        try:
            self.proc = subprocess.Popen(self.argv(self.sock_path), env=dict(self.env, LLAMA_API_KEY=self.key),
                                         stdin=subprocess.DEVNULL,
                                         stdout=log, stderr=log, start_new_session=True, umask=0o077)
        except OSError as exc:                   # program missing, not executable, ...
            self.retry_at = self.now() + BACKOFF_S
            raise WorkerError(f"worker could not start: {exc.strerror}") from None
        finally:
            os.umask(old)
            log.close()                          # the child keeps its own copy of the file
        deadline = self.now() + START_TIMEOUT
        while self.now() < deadline:
            if self.proc.poll() is not None:
                break                            # died while loading (no GPU? out of memory?)
            try:
                if self._get("/health", 2)[0] == 200:
                    self.last_used = self.now()
                    return
            except OSError:
                pass                             # not listening yet
            time.sleep(0.2)
        self._stop()
        self.retry_at = self.now() + BACKOFF_S
        raise WorkerError(f"worker did not start (see {log_path})")

    def _stop(self):
        if self.proc is not None:
            if self.proc.poll() is None:
                self.proc.terminate()            # SIGTERM: let it free the GPU cleanly
                try:
                    self.proc.wait(5)
                except subprocess.TimeoutExpired:
                    self.proc.kill()             # SIGKILL: it did not listen
                    self.proc.wait()
            self.proc = None
        if os.path.exists(self.sock_path):
            os.unlink(self.sock_path)

    def _post(self, path, body, timeout):
        c = UnixHTTP(self.sock_path, timeout)
        try:
            c.request("POST", path, json.dumps(body),
                      {"Content-Type": "application/json", "Authorization": f"Bearer {self.key}"})
            r = c.getresponse()
            return r.status, r.read()
        finally:
            c.close()

    def _get(self, path, timeout):
        c = UnixHTTP(self.sock_path, timeout)
        try:
            c.request("GET", path)
            r = c.getresponse()
            return r.status, r.read()
        finally:
            c.close()
