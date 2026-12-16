"""pytest setup for linkV.

1. GUARD: no test may run a real power, lock or logout command on this PC. Since Unit 6 power is
   live (behind the confirmation), so a test that wired a real Runner by mistake could power off
   the owner's machine. Every process start in the test process goes through subprocess.Popen;
   this refuses those commands BEFORE anything runs. (Daemons that tests start as separate
   processes run without --live, so they only print what they would do.)

2. Mutation testing (mutmut):

mutmut runs each mutant's tests in its own process. A mutant can loop forever while allocating
memory (an uncapped run OOM-killed VS Code once). mutmut therefore runs in a memory-capped scope,
and the kernel kills a process when the cap is hit. This makes sure it kills the MUTANT's process
(oom_score_adj 1000 = "kill me first"), not mutmut itself. Raising your own score needs no root.
A normal `pytest` run is not affected.
"""

import os
import subprocess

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


def pytest_sessionstart(session):
    if "__mutmut_" in os.environ.get("MUTANT_UNDER_TEST", ""):
        with open("/proc/self/oom_score_adj", "w") as f:
            f.write("1000")
