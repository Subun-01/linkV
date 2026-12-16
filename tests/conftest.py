"""pytest setup for linkV. One thing only, for mutation testing (mutmut).

mutmut runs each mutant's tests in its own process. A mutant can loop forever while allocating
memory (an uncapped run OOM-killed VS Code once). mutmut therefore runs in a memory-capped scope,
and the kernel kills a process when the cap is hit. This makes sure it kills the MUTANT's process
(oom_score_adj 1000 = "kill me first"), not mutmut itself. Raising your own score needs no root.
A normal `pytest` run is not affected.
"""

import os


def pytest_sessionstart(session):
    if "__mutmut_" in os.environ.get("MUTANT_UNDER_TEST", ""):
        with open("/proc/self/oom_score_adj", "w") as f:
            f.write("1000")
