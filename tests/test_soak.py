"""Soak test: many requests through ONE daemon must not leak files, threads, processes or memory.
A service that runs all day dies of slow leaks, not of single bugs. FAKE executor and mic; the REAL
Speaker and notify() start real processes (FAKE Piper, pw-play and notify-send), which is where
leaks usually hide: pipes not closed, children not reaped (zombies)."""

import asyncio
import os
import socket
import tempfile
import threading
import sys
import time

from linkv import daemon, linkone, policy, tts

HERE = os.path.dirname(os.path.abspath(__file__))


def counts():
    fds = len(os.listdir("/proc/self/fd"))
    rss = int(open("/proc/self/statm").read().split()[1]) * os.sysconf("SC_PAGE_SIZE") // 2**20
    children = [p for p in os.listdir("/proc") if p.isdigit() and
                open(f"/proc/{p}/stat").read().split(") ")[-1].split()[1] == str(os.getpid())]
    return fds, threading.active_count(), rss, children


def test_600_mixed_requests_leak_nothing(monkeypatch, tmp_path):
    runtime = tempfile.mkdtemp(prefix="lvs")
    monkeypatch.setenv("XDG_RUNTIME_DIR", runtime)
    monkeypatch.setenv("PATH", os.path.join(HERE, "fakebin") + os.pathsep + os.environ["PATH"])   # FAKE notify-send
    monkeypatch.setenv("FAKEBIN_LOG", str(tmp_path / "ran"))
    speaker = tts.Speaker(piper=lambda: [sys.executable, os.path.join(HERE, "fake_piper.py")],
                          play=lambda rate: [sys.executable, os.path.join(HERE, "fake_pwplay.py"), "--rate", str(rate)])
    path = os.path.join(runtime, "linkv", "control.sock")
    clock = [0.0]
    gate = policy.Gate(lambda tool, args: f"did {tool}", macros=lambda: {}, now=lambda: clock[0])

    def mic(stop, ended):
        ended()
        return "turn the volume down"
    loop = asyncio.new_event_loop()
    srv = loop.run_until_complete(daemon.start(gate, path, listen=mic, speaker=speaker, notify=daemon.notify,
                                               expire_s=0.05))
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    requests = [
        {"cmd": "call", "tool": "volume", "args": {"action": "up"}},
        {"cmd": "say", "text": "what's the battery level"},
        {"cmd": "call", "tool": "suspend", "args": {}},
        {"cmd": "confirm"},
        {"cmd": "call", "tool": "reboot", "args": {}},
        {"cmd": "cancel"},
        {"cmd": "ask"},
        {"cmd": "nonsense"},
        {"cmd": "call", "tool": "volume", "args": {"action": "set", "value": 900}},
        {"cmd": "ping"},
    ]
    try:
        for _ in range(5):                                 # warm up: thread pools, caches, imports
            for req in requests:
                linkone.request(req, path, timeout=5)
        time.sleep(0.5)
        speaker.playing()
        before = counts()
        replies = 0
        for i in range(60):
            for req in requests:
                clock[0] += 1.5                            # spaced out: no rate limit, cooldowns pass
                linkone.request(req, path, timeout=5)
                replies += 1
            s = socket.socket(socket.AF_UNIX)              # and a client that connects and vanishes
            s.connect(path)
            s.close()
        time.sleep(0.5)                                    # let timers, sounds and connections settle
        speaker.playing()                                  # what the daemon's idle loop does every 5 s
        after = counts()
    finally:
        speaker.stop()
        loop.call_soon_threadsafe(srv.close)
        loop.call_soon_threadsafe(loop.stop)
        thread.join(2)
    assert replies == 600
    fds, threads, rss, children = after
    assert fds <= before[0] + 2, (before, after)           # open files
    assert threads <= before[1] + 2, (before, after)       # threads
    assert len(children) <= 2, children                    # at most the last sound still playing; no zombies
    assert len((tmp_path / "ran").read_text().splitlines()) >= 60     # notify-send really ran
    assert rss - before[2] < 15, (before, after)           # MB
