"""`linkv daemon`: owns the policy gate and listens on $XDG_RUNTIME_DIR/linkv/control.sock.

Protocol (same as linkONE's control socket): connect, send ONE JSON line, read ONE JSON line.
  {"cmd":"call","tool":"volume","args":{"action":"down"}}   -> the gate's reply
  {"cmd":"say","text":"turn the volume down"}              -> router, then the gate's reply (+ tier, ms)
  {"cmd":"confirm"} / {"cmd":"cancel"}                     -> the gate's reply
  {"cmd":"ping"}                                            -> {"ok":true,"live":..,"pending":..}
Only our own user can connect: socket 0600 in a 0700 dir, and the kernel tells us the
client's uid (SO_PEERCRED), which must equal ours. No network port exists.
"""

import asyncio
import json
import os
import signal
import socket
import struct
import sys
import time

from . import policy, router
from . import tools as T
from . import worker as W

MAX_REQUEST = 4096


def socket_path():
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if not runtime or not os.path.isabs(runtime):
        raise SystemExit("XDG_RUNTIME_DIR is not set (not in a login session?)")
    return os.path.join(runtime, "linkv", "control.sock")


def log(msg):
    print(msg, file=sys.stderr, flush=True)    # under systemd this lands in the journal (Unit 6)


def handle(gate, req, live=False):
    """One request dict -> one reply dict. Pure logic, no sockets: easy to test."""
    cmd = req.get("cmd") if isinstance(req, dict) else None
    if cmd == "call":
        tool, args = req.get("tool"), req.get("args", {})
        if not isinstance(tool, str):
            return {"ok": False, "error": "tool must be text"}
        reply = gate.submit(tool, args)
        # audit line: tool name and outcome only. Never args (a chat reply may hold personal text).
        log(f"call {tool[:40]!r} -> {reply.get('status') or 'refused: ' + reply.get('error', '')}")
        return reply
    if cmd == "confirm":
        reply = gate.confirm()
        log(f"confirm -> {reply.get('status') or 'refused: ' + reply.get('error', '')}")
        return reply
    if cmd == "cancel":
        return gate.cancel()
    if cmd == "ping":
        return {"ok": True, "live": live, "pending": gate.pending[0] if gate.pending else None}
    return {"ok": False, "error": "unknown command"}


def understand(text, ask_llm, macros):
    """Sentence -> {"call", "tier", "ms"}. Slow (the LLM), so it runs OUTSIDE the gate's lock."""
    try:
        names = set(macros())
    except T.ToolError:
        names = set()                              # broken macro file: just no macro names
    t0 = time.monotonic()
    call, tier = router.route(text, ask_llm, names)
    return {"call": call, "tier": tier, "ms": round((time.monotonic() - t0) * 1000, 1)}


def act(gate, u):
    """The router's proposal -> the gate (fast, under the lock). Logs tier and result, never the sentence."""
    call = u["call"]
    if call is None:
        reply = {"ok": False, "error": "Sorry, I didn't get that." if u["tier"] != "failed"
                 else "Sorry, I couldn't understand that right now."}
    else:
        reply = gate.submit(call["tool"], call["args"])
    reply.update(tier=u["tier"], ms=u["ms"])
    tool = call["tool"] if call else "-"
    log(f"say via {u['tier']} ({u['ms']} ms) -> {tool} -> {reply.get('status') or 'refused: ' + reply.get('error', '')}")
    return reply


def no_llm(messages, schema):
    raise W.WorkerError("no LLM in this daemon")


def _peer_uid(writer):
    sock = writer.get_extra_info("socket")
    creds = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    return struct.unpack("3i", creds)[1]


async def start(gate, path, live=False, ask_llm=no_llm):
    """Prepare the private dir, refuse to run twice, bind the socket. Returns the asyncio server."""
    folder = os.path.dirname(path)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    info = os.stat(folder)
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise SystemExit(f"{folder} must be owned by you with mode 0700")
    if os.path.exists(path):
        probe = socket.socket(socket.AF_UNIX)
        try:
            probe.connect(path)                    # someone answers: a daemon is already running
            raise SystemExit("another linkv daemon is already running")
        except ConnectionRefusedError:
            os.unlink(path)                        # stale file from a crash: safe to replace
        finally:
            probe.close()
    lock = asyncio.Lock()                          # one request at a time: the gate is not thread-safe
    say_lock = asyncio.Lock()                      # one sentence at a time through the router

    async def client(reader, writer):
        try:
            if _peer_uid(writer) != os.getuid():
                return                             # another user: say nothing, just close
            try:
                line = await asyncio.wait_for(reader.readline(), 2)
                if not line.endswith(b"\n"):
                    raise ValueError("no newline")
                req = json.loads(line)
            except (ValueError, asyncio.TimeoutError):   # too long, not JSON, too slow
                reply = {"ok": False, "error": "bad request"}
            else:
                if isinstance(req, dict) and req.get("cmd") == "say":
                    async with say_lock:           # understanding: slow, but does not hold the gate
                        u = await asyncio.to_thread(understand, req.get("text"), ask_llm, gate.macros)
                    async with lock:
                        reply = await asyncio.to_thread(act, gate, u)
                else:
                    async with lock:               # executors may block (subprocess): use a thread
                        reply = await asyncio.to_thread(handle, gate, req, live)
            writer.write(json.dumps(reply).encode() + b"\n")
            await writer.drain()
        except (ConnectionError, OSError):
            pass
        finally:
            writer.close()

    old = os.umask(0o077)                          # the socket file is born 0600: no window where others can connect
    try:
        server = await asyncio.start_unix_server(client, path, limit=MAX_REQUEST)
    finally:
        os.umask(old)
    os.chmod(path, 0o600)
    return server


def main(live=False):
    runner = T.Runner(live=live)
    gate = policy.Gate(T.make_execute(runner))
    path = socket_path()
    worker = W.Worker(os.path.join(os.path.dirname(path), "llm.sock"))
    started = False                                # only remove the socket if WE made it

    async def run():
        nonlocal started
        server = await start(gate, path, live, ask_llm=worker.ask)
        started = True
        # Stop cleanly on Ctrl+C (SIGINT) AND on SIGTERM (what systemd and `kill` send).
        # Set explicitly: a program started in the background by a script inherits
        # "ignore SIGINT", so relying on Python's KeyboardInterrupt is not enough.
        stop = asyncio.Event()
        for sig in (signal.SIGINT, signal.SIGTERM):
            asyncio.get_running_loop().add_signal_handler(sig, stop.set)
        log(f"linkv daemon listening on {path} ({'LIVE' if live else 'DRY-RUN'}; power stays dry-run until Unit 6)")
        async def idle_loop():                     # stop the LLM worker after IDLE_S without questions
            while True:
                await asyncio.sleep(5)
                if await asyncio.to_thread(worker.idle_check):
                    log("LLM worker stopped (idle): GPU memory freed")
        idle = asyncio.create_task(idle_loop())
        async with server:
            await stop.wait()
        idle.cancel()
        await asyncio.to_thread(worker.stop)
        log("stopped")

    try:
        asyncio.run(run())
    finally:
        if started and os.path.exists(path):       # never delete another daemon's socket
            os.unlink(path)
