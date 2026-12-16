"""`linkv daemon`: owns the policy gate and listens on $XDG_RUNTIME_DIR/linkv/control.sock.

Protocol (same as linkONE's control socket): connect, send ONE JSON line, read ONE JSON line.
  {"cmd":"call","tool":"volume","args":{"action":"down"}}   -> the gate's reply
  {"cmd":"say","text":"turn the volume down"}              -> router, then the gate's reply (+ tier, ms)
  {"cmd":"ask"}            the hotkey (`linkv ask`), a small state machine:
        idle                   -> beep, listen (mic), beep, whisper, router, gate; SPEAK the reply
        listening              -> stop listening now (you finished talking)
        a confirm is pending   -> THIS press is the physical confirmation (1 to 8 s after the question)
        busy (thinking/acting) -> ignored, with a low beep
      Voice in -> voice out: only `ask` speaks. Typed commands (call, say) answer in the terminal.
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
import subprocess
import sys
import threading
import time

from . import audio, policy, router, tts
from . import tools as T
from . import worker as W

MAX_REQUEST = 4096
# A key press confirms a risky action only if it comes at least this long after the question.
# Why: with "press again to stop listening", a stop press can arrive just AFTER the recording
# already ended by itself, right when the question appears. That press must not confirm power off.
CONFIRM_MIN_S = 1.0


def socket_path():
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if not runtime or not os.path.isabs(runtime):
        raise SystemExit("XDG_RUNTIME_DIR is not set (not in a login session?)")
    return os.path.join(runtime, "linkv", "control.sock")


def log(msg):
    # under systemd this lands in the journal (Unit 6), which adds its own time
    print(time.strftime("%H:%M:%S"), msg, file=sys.stderr, flush=True)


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


def no_mic(stop):
    raise audio.AudioError("no microphone in this daemon")


LABELS = {"suspend": "Suspend", "poweroff": "Power off", "reboot": "Restart"}


def question(pending):
    """The pending risky action -> the spoken question. (The notification keeps the gate's text.)"""
    tool, args, _ = pending
    label = LABELS.get(tool) or (f"Run {args['name']}" if tool == "macro" else tool)
    return f"{label}? Press the key again to confirm."


def notify(text):
    """Desktop notification: what was understood or done, also when speech is off. Never fails.
    --transient: GNOME does not keep it in the notification list (a chat reply may be personal).
    "--" ends the options, so a reply that starts with "-" cannot become a notify-send option."""
    try:
        subprocess.run(["notify-send", "--app-name=linkV", "--transient", "--expire-time=4000", "--",
                        "linkV", text[:300]], timeout=2, capture_output=True)
    except (OSError, subprocess.TimeoutExpired):
        pass


def _peer_uid(writer):
    sock = writer.get_extra_info("socket")
    creds = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    return struct.unpack("3i", creds)[1]


async def start(gate, path, live=False, ask_llm=no_llm, listen=no_mic, warm=None, notify=lambda text: None,
                speaker=None, expire_s=policy.CONFIRM_S + 0.2):
    """Prepare the private dir, refuse to run twice, bind the socket. Returns the asyncio server.

    listen(stop_event, ended) -> text or None: the mic + whisper (audio.listen). warm(): start the LLM early.
    notify(text): show feedback. speaker: tts.Speaker (or tts.Silent). All are fakes in the tests.
    expire_s: when to announce that a voice-asked confirmation ran out (tests make it short)."""
    speaker = speaker or tts.Silent()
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
    # The hotkey's state. Only touched from the event loop (one thread), so no lock is needed:
    # every check-and-set below happens without an `await` in between.
    hot = {"mode": "idle", "stop": None}           # mode: idle | listening | busy
    tasks = set()                                  # running timers: keep a reference, or Python may drop them

    def background(fn, *args):
        """Run fn in a thread and do not wait: a notification must never hold up the loop
        (a second key press has to get through at once). Errors are dropped: best effort."""
        def quiet():
            try:
                fn(*args)
            except Exception:
                pass                               # e.g. the LLM failed to warm: ask() reports it later
        asyncio.get_running_loop().run_in_executor(None, quiet)

    async def sentence(text):
        async with say_lock:                       # understanding: slow, but does not hold the gate
            u = await asyncio.to_thread(understand, text, ask_llm, gate.macros)
        async with lock:
            return await asyncio.to_thread(act, gate, u)

    def answer(reply):
        """Show AND speak the outcome. Never logged: a chat reply may be personal."""
        shown = reply.get("text") or reply.get("error", "")
        background(notify, shown)
        background(speaker.say, shown)

    async def expire(p):
        """A voice-asked confirmation ran out: say so, instead of silently forgetting it."""
        await asyncio.sleep(expire_s)
        async with lock:
            if gate.pending is not p or gate.now() <= p[2]:
                return                             # confirmed, replaced, or (fake clock) not yet due
            gate.cancel()
        log("ask: confirmation timed out -> cancelled")
        background(notify, "Cancelled: not confirmed in time.")
        if hot["mode"] == "idle":                  # never speak into the mic while you are talking
            background(speaker.say, "Cancelled.")

    async def ask(why):
        if hot["mode"] == "listening":
            hot["stop"].set()                      # second press: "I have finished talking"
            log("ask: press -> stop listening")
            return {"ok": True, "status": "stopping", "text": "Stopped listening."}
        if hot["mode"] == "busy":                  # ignored: no queue, no race. But SAY so, or the
            log("ask: press -> ignored (busy)")    # next press does something you do not expect
            background(notify, "Still working on the last one...")
            background(speaker.beep, "error")
            return {"ok": False, "error": "busy"}
        if gate.pending and gate.now() <= gate.pending[2]:
            asked_at = gate.pending[2] - policy.CONFIRM_S
            if gate.now() - asked_at < CONFIRM_MIN_S:
                log("ask: press -> ignored (too soon to be a confirmation)")
                background(notify, "Too soon. Press again to confirm.")
                return {"ok": False, "error": "too soon to confirm"}   # the question keeps playing
            log("ask: press -> confirm")
            speaker.stop()                         # cut the question: you answered it (fast: no await)
            async with lock:                       # a risky action waits: this press confirms it
                reply = await asyncio.to_thread(handle, gate, {"cmd": "confirm"}, live)
            answer(reply)
            return reply
        hot["mode"], hot["stop"] = "listening", threading.Event()
        log("ask: press -> listen")
        try:
            background(notify, "Listening...")
            if warm:                               # load the LLM while you talk (hides 2-3 s)
                background(warm)
            # Rising beep = "speak now". It also cuts a reply that is still playing (barge-in).
            # Wait for its end: the mic must not hear it (it would look like speech).
            await asyncio.to_thread(speaker.beep, "listen", True)
            t0 = time.monotonic()
            try:
                # falling beep the moment the recording is kept, before whisper: "got it"
                text = await asyncio.to_thread(listen, hot["stop"], lambda: speaker.beep("done"))
            except audio.AudioError as exc:
                text, reply = None, {"ok": False, "error": f"Microphone or speech problem: {exc}"}
            else:
                reply = {"ok": False, "error": "I didn't catch that."}
            heard_ms = round((time.monotonic() - t0) * 1000)
            hot["mode"] = "busy"
            log(f"ask: {'heard' if text else 'nothing usable'} after {heard_ms} ms")   # never the words
            if text:
                reply = await sentence(text)
            reply["heard_ms"] = heard_ms
            if why and text:
                reply["heard"] = text              # only back to YOUR terminal, never logged
        finally:
            hot["mode"], hot["stop"] = "idle", None
        if reply.get("status") == "confirm" and gate.pending:
            background(notify, reply["text"])
            background(speaker.say, question(gate.pending))
            task = asyncio.get_running_loop().create_task(expire(gate.pending))
            tasks.add(task)
            task.add_done_callback(tasks.discard)
        else:
            answer(reply)
        return reply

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
                    reply = await sentence(req.get("text"))
                elif isinstance(req, dict) and req.get("cmd") == "ask":
                    reply = await ask(req.get("why") is True)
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


def main(live=False, quiet=False):
    runner = T.Runner(live=live)
    speaker = tts.Silent() if quiet else tts.Speaker(log=log)
    gate = policy.Gate(T.make_execute(runner))
    path = socket_path()
    worker = W.Worker(os.path.join(os.path.dirname(path), "llm.sock"))
    started = False                                # only remove the socket if WE made it

    async def run():
        nonlocal started
        server = await start(gate, path, live, ask_llm=worker.ask, listen=audio.listen,
                             warm=worker.warm, notify=notify, speaker=speaker)
        started = True
        # Stop cleanly on Ctrl+C (SIGINT) AND on SIGTERM (what systemd and `kill` send).
        # Set explicitly: a program started in the background by a script inherits
        # "ignore SIGINT", so relying on Python's KeyboardInterrupt is not enough.
        stop = asyncio.Event()
        for sig in (signal.SIGINT, signal.SIGTERM):
            asyncio.get_running_loop().add_signal_handler(sig, stop.set)
        log(f"linkv daemon listening on {path} ({'LIVE' if live else 'DRY-RUN'}; power stays dry-run until Unit 6)"
            f"{'; quiet: no speech, no beeps' if quiet else ''}")
        async def idle_loop():                     # stop the LLM worker after IDLE_S without questions
            while True:
                await asyncio.sleep(5)
                speaker.playing()                  # also reaps finished sound processes (no zombies)
                if await asyncio.to_thread(worker.idle_check):
                    log("LLM worker stopped (idle): GPU memory freed")
        idle = asyncio.create_task(idle_loop())
        async with server:
            await stop.wait()
        idle.cancel()
        speaker.stop()
        await asyncio.to_thread(worker.stop)
        log("stopped")

    try:
        asyncio.run(run())
    finally:
        if started and os.path.exists(path):       # never delete another daemon's socket
            os.unlink(path)
