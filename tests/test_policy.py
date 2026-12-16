"""Tests for the policy gate (linkv/policy.py). A fake clock and a fake executor: nothing real runs."""

import pytest

from linkv import policy
from linkv import tools as T


class Clock:
    """Fake time: tests move it forward by hand."""
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def gate():
    ran = []                                    # every action that was really executed

    def execute(tool, args):
        ran.append((tool, args))
        return f"did {tool}"

    clock = Clock()
    deck = {"term": {"argv": ["/usr/bin/true"], "risk": "safe"},
            "risky": {"argv": ["/usr/bin/true"], "risk": "confirm"}}
    g = policy.Gate(execute, macros=lambda: deck, now=clock)
    g.ran, g.clock = ran, clock
    return g


# ---- 1. whitelist and 2. schema --------------------------------------------------------------
def test_safe_tool_runs_at_once(gate):
    r = gate.submit("volume", {"action": "down"})
    assert r == {"ok": True, "status": "done", "text": "did volume"}
    assert gate.ran == [("volume", {"action": "down"})]


def test_unknown_tool_is_refused(gate):
    assert gate.submit("rm_rf", {})["ok"] is False
    assert gate.ran == []


@pytest.mark.parametrize("tool,args", [
    ("volume", {}),                                       # missing required
    ("volume", {"action": "louder"}),                     # not in enum
    ("volume", {"action": "set", "value": 101}),          # above bound
    ("volume", {"action": "set", "value": -1}),           # below bound
    ("volume", {"action": "set", "value": 30.0}),         # float, not int
    ("volume", {"action": "set", "value": "30"}),         # text, not int
    ("volume", {"action": "set", "value": True}),         # bool sneaks through isinstance(int)
    ("volume", {"action": "set"}),                        # set needs value (tool's extra rule)
    ("volume", {"action": "up", "value": 5}),             # value only with set
    ("volume", {"action": "up", "shell": "rm -rf ~"}),    # unknown key
    ("lock", {"x": 1}),
    ("lock", None),                                       # args not an object
    ("macro", {"name": ""}),                              # empty text
    ("macro", {"name": "x" * 33}),                        # too long
    ("macro", {"name": 7}),                               # not text
    ("chat", {"reply": "x" * 301}),
    ("system_status", {"what": "passwords"}),
])
def test_bad_args_are_refused_and_nothing_runs(gate, tool, args):
    r = gate.submit(tool, args)
    assert r["ok"] is False and "error" in r
    assert gate.ran == []


def test_bounds_are_inclusive(gate):
    assert gate.submit("volume", {"action": "set", "value": 0})["ok"]
    assert gate.submit("volume", {"action": "set", "value": 100})["ok"]


def test_every_tool_spec_is_well_formed():
    for name, spec in T.TOOLS.items():
        assert set(spec["required"]) <= set(spec["args"]), name
        assert spec["risk"] in ("safe", "confirm", "macro"), name
        assert callable(spec["run"]), name


# ---- 3. rate limit and cooldown --------------------------------------------------------------
def test_rate_limit(gate):
    for _ in range(policy.RATE):
        assert gate.submit("volume", {"action": "up"})["ok"]
    assert "too many" in gate.submit("volume", {"action": "up"})["error"]
    gate.clock.t += policy.WINDOW + 0.1                   # the window slides past
    assert gate.submit("volume", {"action": "up"})["ok"]


def test_rate_limit_window_edge(gate):
    for _ in range(policy.RATE):
        gate.submit("volume", {"action": "up"})
    gate.clock.t += policy.WINDOW                         # exactly WINDOW later: still inside
    assert gate.submit("volume", {"action": "up"})["ok"] is False


def test_cooldown(gate):
    assert gate.submit("lock", {})["ok"]
    assert "just used" in gate.submit("lock", {})["error"]
    gate.clock.t += 2
    assert gate.submit("lock", {})["ok"]


def test_refused_calls_do_not_use_up_the_rate(gate):
    for _ in range(50):
        gate.submit("volume", {"action": "nope"})
    assert gate.submit("volume", {"action": "up"})["ok"]


# ---- 4. risk: confirmation ------------------------------------------------------------------
def test_power_waits_for_confirm_then_runs_once(gate):
    r = gate.submit("poweroff", {})
    assert r["ok"] and r["status"] == "confirm"
    assert gate.ran == []                                  # NOT run yet
    assert gate.confirm()["status"] == "done"
    assert gate.ran == [("poweroff", {})]
    assert gate.confirm()["ok"] is False                   # single use
    assert len(gate.ran) == 1


def test_confirm_expires(gate):
    gate.submit("suspend", {})
    gate.clock.t += policy.CONFIRM_S + 0.01
    assert "expired" in gate.confirm()["error"]
    assert gate.ran == []


def test_confirm_just_in_time(gate):
    gate.submit("suspend", {})
    gate.clock.t += policy.CONFIRM_S                       # exactly on the deadline: still allowed
    assert gate.confirm()["ok"]


def test_any_new_call_drops_the_pending_action(gate):
    gate.submit("reboot", {})
    r = gate.submit("volume", {"action": "up"})
    assert r["ok"]
    assert gate.confirm()["ok"] is False                   # reboot is gone
    assert ("reboot", {}) not in gate.ran


def test_a_refused_call_also_drops_the_pending_action(gate):
    gate.submit("reboot", {})
    gate.submit("volume", {"action": "nope"})
    assert gate.confirm()["ok"] is False


def test_cancel(gate):
    gate.submit("poweroff", {})
    assert gate.cancel()["status"] == "cancelled"
    assert gate.confirm()["ok"] is False and gate.ran == []


def test_confirm_with_nothing_pending(gate):
    assert gate.confirm() == {"ok": False, "error": "nothing to confirm"}


def test_power_cooldown_is_checked_again_at_confirm_time(gate):
    gate.submit("suspend", {})
    gate.confirm()                                         # ran at t
    gate.clock.t += 11
    gate.submit("suspend", {})
    gate.clock.t -= 10.5                                   # pretend: confirm arrives within the cooldown
    assert "just used" in gate.confirm()["error"]


def test_macro_risk_comes_from_the_deck(gate):
    assert gate.submit("macro", {"name": "term"})["status"] == "done"
    gate.clock.t += 1                                      # macros share a 1 s cooldown
    assert gate.submit("macro", {"name": "risky"})["status"] == "confirm"
    assert "no macro" in gate.submit("macro", {"name": "ghost"})["error"]


def test_broken_macro_file_disables_macros_only(gate):
    def broken():
        raise T.ToolError("bad file")
    gate.macros = broken
    assert "macros disabled" in gate.submit("macro", {"name": "term"})["error"]
    assert gate.submit("volume", {"action": "up"})["ok"]


def test_executor_failure_is_a_reply_not_a_crash(gate):
    def fail(tool, args):
        raise T.ToolError("No media player is running.")
    gate.execute = fail
    assert gate.submit("media", {"action": "next"}) == {"ok": False, "error": "No media player is running."}


# ---- exact replies (found by mutmut: a refusal must say ok False, not only carry an error) ----
def test_exact_refusal_replies(gate):
    assert gate.submit("rm_rf", {}) == {"ok": False, "error": "unknown tool 'rm_rf'"}
    assert gate.submit("lock", None) == {"ok": False, "error": "lock: args must be an object"}
    assert gate.submit("volume", {"action": "set", "value": 101}) == {
        "ok": False, "error": "volume: value must be a whole number from 0 to 100"}
    assert gate.submit("macro", {"name": "ghost"}) == {"ok": False, "error": "no macro called 'ghost'"}
    for _ in range(policy.RATE):
        gate.submit("volume", {"action": "up"})
    assert gate.submit("volume", {"action": "up"}) == {"ok": False, "error": "too many actions, wait a few seconds"}


def test_exact_macro_disabled_reply(gate):
    def broken():
        raise T.ToolError("bad file")
    gate.macros = broken
    assert gate.submit("macro", {"name": "term"}) == {"ok": False, "error": "macros disabled: bad file"}


def test_exact_confirm_replies(gate):
    assert gate.submit("poweroff", {}) == {"ok": True, "status": "confirm", "text": "Confirm poweroff within 8 seconds."}
    gate.clock.t += policy.CONFIRM_S + 1
    assert gate.confirm() == {"ok": False, "error": "poweroff expired, nothing done"}


def test_exact_cooldown_at_confirm_reply(gate):
    gate.submit("suspend", {})
    gate.confirm()
    gate.clock.t += 11
    gate.submit("suspend", {})
    gate.clock.t -= 10.5
    assert gate.confirm() == {"ok": False, "error": "suspend was just used, wait 10 seconds"}


def test_exact_cancel_replies(gate):
    assert gate.cancel() == {"ok": True, "status": "cancelled", "text": "Nothing pending."}
    gate.submit("reboot", {})
    assert gate.cancel() == {"ok": True, "status": "cancelled", "text": "Cancelled reboot."}


def test_text_length_bounds_are_inclusive(gate):
    assert gate.submit("chat", {"reply": "x"})["ok"]                # 1 character: allowed
    assert gate.submit("chat", {"reply": "x" * 300})["ok"]          # exactly the maximum: allowed
    assert gate.submit("chat", {"reply": ""})["ok"] is False        # empty: refused
