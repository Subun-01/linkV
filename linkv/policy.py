"""The policy gate: the ONE place that decides whether a proposed action may run.

Every proposal (typed `linkv call`, the rule matcher, the LLM) is untrusted and goes through:
  1. whitelist   the tool must be in tools.TOOLS
  2. schema      args: right types, in the enum, inside bounds, no unknown keys. REJECT, never clamp:
                 "volume 900" means something misunderstood; quietly using 100 would hide that.
  3. rate limit  at most RATE actions per WINDOW seconds overall, plus a per-tool cooldown
  4. risk        safe -> run now. confirm -> park it as the ONE pending action; `confirm()` within
                 CONFIRM_S seconds runs it once; anything else (a new call, cancel, timeout) drops it.
Replies are small dicts: {"ok": bool, "status": "done"|"confirm"|"cancelled", "text"| "error"}.
"""

import time
from collections import deque

from . import tools as T

RATE, WINDOW = 10, 10.0     # 10 actions per 10 s
CONFIRM_S = 8.0             # seconds to confirm a risky action


def check_args(tool, args):
    """Return None if args fit the tool's schema, else a short reason."""
    spec = T.TOOLS[tool]
    if not isinstance(args, dict):
        return "args must be an object"
    unknown = set(args) - set(spec["args"])
    if unknown:
        return f"unknown argument {sorted(unknown)[0]}"
    for name in spec["required"]:
        if name not in args:
            return f"missing argument {name}"
    for name, value in args.items():
        kind = spec["args"][name]
        if kind[0] == "enum" and value not in kind[1]:
            return f"{name} must be one of {kind[1]}"
        # bool is a subclass of int in Python (True == 1), so exclude it explicitly
        if kind[0] == "int" and (type(value) is not int or not kind[1] <= value <= kind[2]):
            return f"{name} must be a whole number from {kind[1]} to {kind[2]}"
        if kind[0] == "str" and (not isinstance(value, str) or not 0 < len(value) <= kind[1]):
            return f"{name} must be text of 1 to {kind[1]} characters"
    if "check" in spec:
        return spec["check"](args)
    return None


class Gate:
    """Holds the state the rules need: recent actions, last run per tool, the pending action.

    execute(tool, args) -> text  does the real work (tests pass a fake).
    macros() -> {name: {...}}    the current macro deck (re-read each time, so edits apply).
    now() -> seconds             a clock (tests pass a fake one to "wait" 8 s instantly).
    """

    def __init__(self, execute, macros=T.load_macros, now=time.monotonic):
        self.execute, self.macros, self.now = execute, macros, now
        self.recent = deque()          # times of recent accepted actions (rate limit)
        self.last_run = {}             # tool -> time it last ran (cooldown)
        self.pending = None            # (tool, args, deadline) waiting for confirm

    def submit(self, tool, args):
        """A new proposal. Any pending confirmation is dropped first (it must be the very next step)."""
        self.pending = None
        if tool not in T.TOOLS:
            return {"ok": False, "error": f"unknown tool {tool!r}"}
        problem = check_args(tool, args)
        if problem:
            return {"ok": False, "error": f"{tool}: {problem}"}
        risk = T.TOOLS[tool]["risk"]
        if risk == "macro":
            try:
                deck = self.macros()
            except T.ToolError as exc:
                return {"ok": False, "error": f"macros disabled: {exc}"}
            if args["name"] not in deck:
                return {"ok": False, "error": f"no macro called {args['name']!r}"}
            risk = deck[args["name"]]["risk"]
        problem = self._limits(tool)
        if problem:
            return {"ok": False, "error": problem}
        self.recent.append(self.now())
        if risk == "confirm":
            self.pending = (tool, args, self.now() + CONFIRM_S)
            return {"ok": True, "status": "confirm",
                    "text": f"Confirm {tool} within {CONFIRM_S:.0f} seconds."}
        return self._run(tool, args)

    def confirm(self):
        """Run the pending action, once, if it has not expired."""
        p, self.pending = self.pending, None          # single use: cleared whatever happens
        if p is None:
            return {"ok": False, "error": "nothing to confirm"}
        tool, args, deadline = p
        if self.now() > deadline:
            return {"ok": False, "error": f"{tool} expired, nothing done"}
        problem = self._cooldown(tool)                # time passed: check again
        if problem:
            return {"ok": False, "error": problem}
        return self._run(tool, args)

    def cancel(self):
        p, self.pending = self.pending, None
        return {"ok": True, "status": "cancelled", "text": f"Cancelled {p[0]}." if p else "Nothing pending."}

    # ---- helpers ----
    def _limits(self, tool):
        while self.recent and self.now() - self.recent[0] > WINDOW:
            self.recent.popleft()                     # forget actions older than the window
        if len(self.recent) >= RATE:
            return "too many actions, wait a few seconds"
        return self._cooldown(tool)

    def _cooldown(self, tool):
        cool = T.TOOLS[tool].get("cooldown", 0)
        last = self.last_run.get(tool)
        if last is not None and self.now() - last < cool:
            return f"{tool} was just used, wait {cool} seconds"
        return None

    def _run(self, tool, args):
        self.last_run[tool] = self.now()
        try:
            return {"ok": True, "status": "done", "text": self.execute(tool, args)}
        except T.ToolError as exc:
            return {"ok": False, "error": str(exc)}
