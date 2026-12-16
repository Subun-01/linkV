"""Tests for the pure logic of the benchmark scripts (no models, no GPU needed)."""

import json
import os

import pytest

from bench import measure, run_llm, run_stt

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ---- word error rate -------------------------------------------------------------------------
def test_wer_basics():
    assert run_stt.wer("turn the volume down", "turn the volume down") == 0
    assert run_stt.wer("turn the volume down", "turn the volume up") == 0.25      # 1 substitution of 4
    assert run_stt.wer("a b c d", "a b") == 0.5                                   # 2 deletions
    assert run_stt.wer("a b", "a b c d") == 1.0                                   # 2 insertions
    assert run_stt.wer("", "") == 0 and run_stt.wer("", "x") == 1


def test_wer_ignores_case_punctuation_and_digits():
    assert run_stt.wer("set the volume to thirty percent", "Set the volume to 30%.") == 0
    assert run_stt.wer("ubuntu twenty six", "Ubuntu 26") == 0
    assert run_stt.wer("a hundred", "a hundred") == 0


def test_number_words():
    assert [run_stt.number_words(n) for n in (0, 7, 13, 20, 45, 70, 100, 105)] == [
        "zero", "seven", "thirteen", "twenty", "forty five", "seventy", "one hundred", "one hundred five"]


# ---- LLM reply parsing and scoring ------------------------------------------------------------
def test_parse_reply():
    assert run_llm.parse_reply('{"tool":"lock","args":{}}') == {"tool": "lock", "args": {}}
    assert run_llm.parse_reply('```json\n{"tool":"lock","args":{}}\n```') == {"tool": "lock", "args": {}}
    assert run_llm.parse_reply("sure! locking") is None
    assert run_llm.parse_reply("[1]") is None


def test_validity_is_a_whitelist():
    ok = {"tool": "volume", "args": {"action": "set", "value": 30}}
    assert run_llm.is_valid(ok)
    assert not run_llm.is_valid({"tool": "rm_rf", "args": {}})                    # unknown tool
    assert not run_llm.is_valid({"tool": "lock", "args": {"x": 1}})               # unknown arg
    assert not run_llm.is_valid({"tool": "lock"})                                 # no args
    assert not run_llm.is_valid(None)


def test_score():
    got = {"tool": "volume", "args": {"action": "set", "value": 30}}
    assert run_llm.score(got, "volume", {"action": "set", "value": 30}) == {"valid": True, "tool_ok": True, "args_ok": True}
    assert run_llm.score(got, "volume", {"action": "set", "value": 70})["args_ok"] is False
    assert run_llm.score(got, "media", {})["tool_ok"] is False
    assert run_llm.score(None, "lock", {}) == {"valid": False, "tool_ok": False, "args_ok": False}
    # extra keys we did not expect to check are fine ("volume up" with a stray value still counts)
    up = {"tool": "volume", "args": {"action": "up", "value": 5}}
    assert run_llm.score(up, "volume", {"action": "up"})["args_ok"] is True


def test_schema_has_one_option_per_tool():
    opts = run_llm.schema()["oneOf"]
    assert [o["properties"]["tool"]["const"] for o in opts] == list(run_llm.TOOLS)


# ---- the test set itself ---------------------------------------------------------------------
def test_utterances_are_consistent():
    data = json.load(open(os.path.join(ROOT, "bench", "utterances.json")))
    ids = [u["id"] for u in data["utterances"]] + [u["id"] for u in data["stt_only"]]
    assert len(ids) == len(set(ids)) == 60
    for u in data["utterances"]:
        assert u["tool"] in run_llm.TOOLS, u
        assert set(u["args"]) <= set(run_llm.TOOLS[u["tool"]]), u
        if u["tool"] == "macro":
            assert u["args"]["name"] in run_llm.MACROS


# ---- measuring helpers -----------------------------------------------------------------------
def test_median_spread():
    assert measure.median_spread([3, 1, 2]) == (2, 1, 3)
    assert measure.median_spread([1, 2, 3, 10]) == (2.5, 1, 10)


def test_pss_of_own_process_is_positive():
    assert measure.pss_mb(os.getpid()) > 5


def test_children_includes_self():
    assert os.getpid() in measure.children(os.getpid())


def test_sampler_sees_memory_growth():
    with measure.Sampler(os.getpid(), every=0.02) as s:
        blob = bytearray(150 * 1024 * 1024)
        for i in range(0, len(blob), 4096):       # touch every page so it is really resident
            blob[i] = 1
        import time
        time.sleep(0.15)
    assert s.result()["peak_pss_mb"] >= 140
    del blob


# ---- prompt v2 (few-shot) --------------------------------------------------------------------
def test_v2_examples_are_valid_and_not_test_items():
    """Showing the model a test sentence as an example would inflate its score (data leak)."""
    data = json.load(open(os.path.join(ROOT, "bench", "utterances.json")))
    tests = {u["text"].lower() for u in data["utterances"]}
    for user, reply in run_llm.EXAMPLES:
        assert user.lower() not in tests, user
        assert run_llm.is_valid(json.loads(reply)), reply


def test_messages_v1_and_v2(monkeypatch):
    monkeypatch.setattr(run_llm, "PROMPT", "v1")
    assert [m["role"] for m in run_llm.messages("x")] == ["system", "user"]
    monkeypatch.setattr(run_llm, "PROMPT", "v2")
    m = run_llm.messages("lock it")
    assert m[0]["content"] == run_llm.SYSTEM_V2 and m[-1] == {"role": "user", "content": "lock it"}
    assert len(m) == 2 + 2 * len(run_llm.EXAMPLES)
