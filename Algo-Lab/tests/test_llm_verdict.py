"""Audit H5: a malformed analyst reply fails closed and is never cached or replayed."""
import json

import pytest

from algolab.agent import multi_agent as MA
from algolab.llm import budget as B
from algolab.ops import state as st

CAND = {"symbol": "EURUSD", "side": "BUY", "time": "t1", "close": 1.1}


class Reply:
    """Stands in for AnalystAgent: returns what the LLM said, parsed the same way the real agent does."""
    def __init__(self, raw):
        self.raw = raw
        self.calls = 0

    def run(self, cand):
        self.calls += 1
        try:
            verdict = MA.clean_verdict(json.loads(self.raw))
        except (TypeError, ValueError):
            verdict = None
        if verdict is None:
            return {**cand, "decision": "SKIP", "confidence": 0, "reason": "invalid LLM verdict", "invalid": True}
        return {**cand, **verdict}


@pytest.fixture
def state_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(st, "STATE_DIR", tmp_path)
    return tmp_path


def cached(analyst):
    return B.CachedAnalyst(analyst, B.TokenBudget(daily_limit=10_000))


@pytest.mark.parametrize("raw", [
    "[1, 2]",                                           # not an object: used to raise TypeError
    "null",
    '{"decision": "TAKE", "confidence": "high"}',       # text confidence: used to raise ValueError in Orchestrator
    '{"decision": "TAKE", "confidence": true}',         # a bool is not a confidence
    '{"decision": "TAKE", "confidence": 1.7}',          # out of range
    '{"decision": "BUY", "confidence": 0.9}',           # unknown decision
    '{"decision": "TAKE"}',                             # missing confidence
    "not json at all",
])
def test_a_malformed_reply_is_skipped_and_never_cached(state_dir, raw):
    analyst = Reply(raw)
    c = cached(analyst)
    out = c.run(CAND)
    assert out["decision"] == "SKIP" and out["confidence"] == 0 and out["reason"] == "invalid LLM verdict"
    assert "invalid" not in out
    assert not (state_dir / "tokens.json").exists() or not json.loads(
        (state_dir / "tokens.json").read_text()).get("cache")

    # The next cycle asks again: the bad reply is not replayed for the rest of the day.
    c.run(CAND)
    assert analyst.calls == 2


def test_a_valid_take_is_cached_and_replayed_without_a_second_call(state_dir):
    analyst = Reply('{"decision": "TAKE", "confidence": 0.8, "reason": "clean trend"}')
    c = cached(analyst)
    first = c.run(CAND)
    assert first["decision"] == "TAKE" and first["confidence"] == 0.8 and first["source"] == "llm"
    second = c.run(CAND)
    assert second["decision"] == "TAKE" and second["source"] == "cache"
    assert analyst.calls == 1


def test_a_bad_entry_already_in_the_cache_is_a_miss(state_dir):
    c = cached(Reply('{"decision": "SKIP", "confidence": 0.2, "reason": "weak"}'))
    key = B.CachedAnalyst.key(CAND)
    st.write_json("tokens.json", {"day": st.now_utc().date().isoformat(), "used": 0, "calls": 0,
                                  "cache": {key: {"decision": "TAKE", "confidence": "high", "reason": "old"}}})
    out = c.run(CAND)
    assert out["decision"] == "SKIP" and out["source"] == "llm"       # the old bad entry was not replayed
    assert c.analyst.calls == 1


def test_clean_verdict_rounds_the_contract_and_truncates_reason():
    v = MA.clean_verdict({"decision": "SKIP", "confidence": 0, "reason": "x" * 500})
    assert v == {"decision": "SKIP", "confidence": 0.0, "reason": "x" * 200}
    assert MA.clean_verdict({"decision": "TAKE", "confidence": float("nan")}) is None


def test_the_real_analyst_agent_flags_a_malformed_reply():
    class FakeLLM:
        def __init__(self, raw):
            self.raw = raw

        def chat(self, messages, json_mode=False):
            return self.raw

    agent = MA.AnalystAgent(FakeLLM('{"decision": "TAKE", "confidence": "high"}'))
    out = agent.run(CAND)
    assert out["invalid"] is True and out["decision"] == "SKIP"
    ok = MA.AnalystAgent(FakeLLM('{"decision": "TAKE", "confidence": 0.7, "reason": "ok"}')).run(CAND)
    assert ok["decision"] == "TAKE" and ok["confidence"] == 0.7 and "invalid" not in ok
