"""Audit M2 (per-symbol data age), L5 (ops lock), L6 (future timestamps), M3 (unvalidated label)."""
import os
import time

import pytest

from algolab.ops import pipeline as OP
from algolab.ops import state as st

P = {"data_dir": "data", "scanner": {"htf": "H4"}}


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(OP, "ROOT", tmp_path)
    monkeypatch.setattr(st, "STATE_DIR", tmp_path / "state")
    (tmp_path / "data").mkdir()
    return tmp_path


def _touch(path, age_min):
    path.write_text("x")
    t = time.time() - age_min * 60
    os.utime(path, (t, t))


def test_one_frozen_feed_is_reported_even_when_the_others_are_fresh(root):
    _touch(root / "data" / "EURUSD_H4.csv", 5)
    _touch(root / "data" / "GBPUSD_H4.csv", 500)           # frozen
    assert OP.stale_symbols(P, ["EURUSD", "GBPUSD"], 120) == ["GBPUSD"]


def test_a_missing_file_and_an_empty_symbol_list_are_stale(root):
    assert OP.stale_symbols(P, ["USDJPY"], 120) == ["USDJPY"]
    assert OP.stale_symbols(P, [], 120) == ["(no symbols configured)"]


def test_a_file_dated_in_the_future_is_stale(root):
    _touch(root / "data" / "EURUSD_H4.csv", -30)
    assert OP.stale_symbols(P, ["EURUSD"], 120) == ["EURUSD"]


def test_guard_refuses_an_account_stamped_in_the_future(root, monkeypatch):
    future = (OP.now_utc().replace(microsecond=0) + __import__("datetime").timedelta(hours=1)).isoformat()
    st.write_json("account.json", {"ts": future, "equity": 10000.0})
    ok, why, _ = OP.guard({"data_dir": "data", "scanner": {"htf": "H4"}, "dry_run": True},
                          {"pipeline": {"max_account_age_minutes": 30, "max_data_age_minutes": 120},
                           "symbols": ["EURUSD"], "risk": {}})
    assert not ok and "future" in why


def test_a_second_ops_run_while_one_holds_the_lock_is_skipped(root, monkeypatch):
    monkeypatch.setattr(OP, "load_profile", lambda: {"dry_run": True})
    calls = []
    monkeypatch.setattr(OP, "run_cycle", lambda: calls.append(1))
    with st.cycle_lock("ops"):
        assert OP.main() == 0
    assert calls == []


def test_the_alert_says_unvalidated_when_the_gate_fails(root, monkeypatch):
    import algolab.backtest.validate as V
    monkeypatch.setattr(V, "validation_gate", lambda: (False, "strategy not validated (run: algolab validate)"))
    sent = []
    monkeypatch.setattr(OP.alerts, "send", lambda text, *a, **k: sent.append(text) or True)
    monkeypatch.setattr(OP, "news_hooks", lambda: None)
    monkeypatch.setattr(OP, "guard", lambda p, ops: (True, "ok", {"open_positions": 0}))
    class FakeOrch:
        def __init__(self, p):
            pass

        def run(self, n=0):
            take = [{"symbol": "EURUSD", "side": "BUY", "time": "t1", "close": 1.1,
                     "decision": "TAKE", "confidence": 0.9, "reason": "ok"}]
            return {"take": take, "reviewed": take}

    monkeypatch.setattr(OP, "Orchestrator", FakeOrch)
    monkeypatch.setattr(OP, "load_profile", lambda: {"dry_run": True, "scanner": {"htf": "H4"}})
    monkeypatch.setattr(OP, "ops_config", lambda: {"pipeline": {}, "symbols": ["EURUSD"], "risk": {}})
    OP.run_cycle()
    assert sent and "UNVALIDATED" in sent[0]
