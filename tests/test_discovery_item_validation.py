"""Per-item validation runner (docs/DISCOVERY_SYMBOL_GENE_PLAN.md, Phase 8).

The replay itself needs real CSV history, so these tests fake only the replay call. The fingerprint, the record
file and the enable gate are the real code, running on a temporary copy of the config.
"""
import json
import shutil
from pathlib import Path

import pytest

from algolab.backtest import item_validate as IV
from algolab.backtest import validate as V
from algolab.framework import scope
from algolab.framework.scope import ScopeError

REPO = Path(__file__).resolve().parents[1]
OPS = ["EURUSD", "GBPUSD"]


@pytest.fixture
def root(tmp_path, monkeypatch):
    shutil.copytree(REPO / "config", tmp_path / "config")
    (tmp_path / "reports").mkdir()
    (tmp_path / "data").mkdir()
    fw = json.loads((tmp_path / "config" / "framework.json").read_text(encoding="utf-8"))
    fw.pop("symbols", None)
    fw.pop("symbols_seeded", None)
    fw["strategies"] = [{"type": "seq_engulfing", "enabled": True, "params": {}},
                        {"type": "seq_ocl", "enabled": False, "params": {"x": 1}}]
    (tmp_path / "config" / "framework.json").write_text(json.dumps(fw), encoding="utf-8")
    scope.seed_once(tmp_path, OPS)
    monkeypatch.setattr(V, "ROOT", tmp_path)
    monkeypatch.setattr(V, "FRAMEWORK_CONFIG", tmp_path / "config" / "framework.json")
    monkeypatch.setattr(V, "REPORT", tmp_path / "reports" / "validation.json")
    return tmp_path


class FakeReplay:
    """Stands in for the real replay: records the arguments and returns a fixed verdict."""

    def __init__(self, passed=True, reasons=None):
        self.passed, self.reasons, self.calls = passed, reasons or ["replay gates passed"], []

    def __call__(self, cfg, keep_fraction=1.0, symbols=None, only_strategy=None, timeframe=None, entry_only=False):
        self.calls.append({"symbols": symbols, "only_strategy": only_strategy, "timeframe": timeframe})
        return {"passed": self.passed, "reasons": self.reasons, "types": [], "trades": 0, "net": 0.0,
                "profit_factor": None}


def test_symbol_pass_writes_a_record_that_lets_the_gate_enable_it(root, monkeypatch):
    fake = FakeReplay(passed=True)
    monkeypatch.setattr(V, "framework_replay", fake)
    scope.promote_symbol(root, "AUDUSD", OPS)
    res = IV.validate_symbol("audusd")
    assert res["passed"] is True
    assert fake.calls == [{"symbols": ["AUDUSD"], "only_strategy": None, "timeframe": None}]   # replayed on that one symbol only
    scope.enable_symbol(root, "AUDUSD", OPS, V.item_base_fingerprint())
    assert "AUDUSD" in scope.enabled_symbols(root, OPS)


def test_symbol_fail_writes_a_failing_record_and_blocks_enable(root, monkeypatch):
    monkeypatch.setattr(V, "framework_replay", FakeReplay(passed=False, reasons=["net -12 not positive"]))
    scope.promote_symbol(root, "AUDUSD", OPS)
    assert IV.validate_symbol("AUDUSD")["passed"] is False
    with pytest.raises(ScopeError, match="net -12 not positive"):
        scope.enable_symbol(root, "AUDUSD", OPS, V.item_base_fingerprint())


def test_a_trading_setting_change_after_validation_makes_it_stale(root, monkeypatch):
    monkeypatch.setattr(V, "framework_replay", FakeReplay(passed=True))
    scope.promote_symbol(root, "AUDUSD", OPS)
    IV.validate_symbol("AUDUSD")
    costs = json.loads((root / "config" / "backtest.json").read_text())
    costs["costs"] = {**costs.get("costs", {}), "_changed": 1}           # a cost setting changed
    (root / "config" / "backtest.json").write_text(json.dumps(costs), encoding="utf-8")
    with pytest.raises(ScopeError, match="stale"):
        scope.enable_symbol(root, "AUDUSD", OPS, V.item_base_fingerprint())


def test_symbol_must_be_listed_once_before_validation(root, monkeypatch):
    fake = FakeReplay()
    monkeypatch.setattr(V, "framework_replay", fake)
    with pytest.raises(ScopeError, match="listed exactly once"):
        IV.validate_symbol("NOPE")
    assert fake.calls == []                                             # nothing replayed, nothing recorded
    assert not (root / "reports" / scope.RECORDS_NAME).exists()


def test_strategy_replayed_alone_even_when_disabled_and_gate_enables_it(root, monkeypatch):
    fake = FakeReplay(passed=True)
    monkeypatch.setattr(V, "framework_replay", fake)
    res = IV.validate_strategy(1)                                       # seq_ocl, disabled entry
    assert res["passed"] is True
    assert fake.calls[0]["only_strategy"] == 1
    assert fake.calls[0]["symbols"] == ["EURUSD", "GBPUSD"]              # the enabled symbols
    scope.enable_strategy(root, 1, V.item_base_fingerprint())
    fw = json.loads((root / "config" / "framework.json").read_text())
    assert fw["strategies"][1]["enabled"] is True


def test_strategy_with_a_duplicate_type_is_refused_not_guessed(root, monkeypatch):
    fw = json.loads((root / "config" / "framework.json").read_text())
    fw["strategies"].append({"type": "seq_engulfing", "enabled": False, "params": {"y": 2}})
    (root / "config" / "framework.json").write_text(json.dumps(fw), encoding="utf-8")
    fake = FakeReplay()
    monkeypatch.setattr(V, "framework_replay", fake)
    with pytest.raises(ScopeError, match="appears 2 times"):
        IV.validate_strategy(0)
    assert fake.calls == []


def test_unknown_strategy_index_is_refused(root, monkeypatch):
    monkeypatch.setattr(V, "framework_replay", FakeReplay())
    with pytest.raises(ScopeError, match="no strategy"):
        IV.validate_strategy(9)


def test_real_replay_narrows_to_the_requested_symbol_and_fails_closed_without_data(root):
    """No fake here: with no CSV history the real replay must fail closed and name the requested symbol."""
    res = V.framework_replay(cfg={}, symbols=["AUDUSD"], only_strategy=0)
    assert res["passed"] is False
    assert any("AUDUSD" in r for r in res["reasons"])


def test_real_replay_with_no_symbols_fails_closed(root):
    res = V.framework_replay(cfg={}, symbols=[], only_strategy=0)
    assert res["passed"] is False and "fail closed" in res["reasons"][0]


def test_cli_exit_code_follows_the_result(root, monkeypatch, capsys):
    monkeypatch.setattr(V, "framework_replay", FakeReplay(passed=True))
    scope.promote_symbol(root, "AUDUSD", OPS)
    assert IV.main(["symbol", "AUDUSD"]) == 0
    monkeypatch.setattr(V, "framework_replay", FakeReplay(passed=False))
    assert IV.main(["strategy", "0"]) == 1
