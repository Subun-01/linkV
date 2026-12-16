"""pytest setup for linkV.

1. GUARD: no test may run a real power, lock or logout command on this PC. Since Unit 6 power is
   live (behind the confirmation), so a test that wired a real Runner by mistake could power off
   the owner's machine. Every process start in the test process goes through subprocess.Popen;
   this refuses those commands BEFORE anything runs. (Daemons that tests start as separate
   processes run without --live, so they only print what they would do.)

2. LEAKS: a FAKE helper (fake_llama.py, fake_pwplay.py, ...) that outlives the test session is a
   bug (a forgotten worker once left 19 fake servers running, ~20 MB each). Each session marks
   its environment; children inherit it; at the end any marked fake still alive is killed and the
   run FAILS. The mark keeps parallel sessions (mutmut) from seeing each other's processes.

3. Mutation testing (mutmut):

mutmut runs each mutant's tests in its own process. A mutant can loop forever while allocating
memory (an uncapped run OOM-killed VS Code once). mutmut therefore runs in a memory-capped scope,
and the kernel kills a process when the cap is hit. This makes sure it kills the MUTANT's process
(oom_score_adj 1000 = "kill me first"), not mutmut itself. Raising your own score needs no root.
A normal `pytest` run is not affected.
"""

import os
import signal
import subprocess
import sys
import time

ALWAYS_FORBIDDEN = {"shutdown", "reboot", "poweroff", "halt", "gnome-session-quit"}
FORBIDDEN_WITH_WORD = {"systemctl", "loginctl", "busctl", "gdbus", "dbus-send"}
FORBIDDEN_WORDS = {"suspend", "poweroff", "reboot", "halt", "hibernate", "hybrid-sleep", "kexec",
                   "suspend-then-hibernate", "lock-session", "lock-sessions", "terminate-session",
                   "terminate-user", "kill-session", "kill-user", "PowerOff", "Reboot", "Suspend", "Hibernate"}


def refuse_power(argv):
    if isinstance(argv, (list, tuple)) and argv:
        program = os.path.basename(str(argv[0]))
        if program in ALWAYS_FORBIDDEN or (program in FORBIDDEN_WITH_WORD and FORBIDDEN_WORDS & set(map(str, argv))):
            raise AssertionError(f"TEST TRIED A REAL POWER/LOCK COMMAND, refused: {argv}")


class GuardedPopen(subprocess.Popen):
    def __init__(self, args, *a, **kw):
        refuse_power(args)
        super().__init__(args, *a, **kw)


subprocess.Popen = GuardedPopen        # subprocess.run() and asyncio use this name too


def leftover_fakes(mark):
    found = []
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            env = open(f"/proc/{pid}/environ", "rb").read().split(b"\0")
            argv = open(f"/proc/{pid}/cmdline", "rb").read().split(b"\0")
        except OSError:                    # gone, or another user's process
            continue
        if f"LINKV_TEST_SESSION={mark}".encode() in env and len(argv) > 1 \
                and os.path.basename(argv[1]).startswith(b"fake_"):
            found.append((int(pid), os.path.basename(argv[1]).decode()))
    return found


def pytest_sessionfinish(session, exitstatus):
    mark = os.environ.get("LINKV_TEST_SESSION")
    for _ in range(20):                    # up to 1 s for helpers that are just finishing
        left = leftover_fakes(mark)
        if not left:
            return
        time.sleep(0.05)
    for pid, _ in left:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    print(f"\nLEAK: FAKE helper processes outlived the tests (killed now): {left}", file=sys.stderr)
    session.exitstatus = 1


def pytest_sessionstart(session):
    os.environ["LINKV_TEST_SESSION"] = f"{os.getpid()}-{time.time_ns()}"
    if "__mutmut_" in os.environ.get("MUTANT_UNDER_TEST", ""):
        with open("/proc/self/oom_score_adj", "w") as f:
            f.write("1000")
