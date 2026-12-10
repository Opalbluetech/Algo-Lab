"""Audit M1 (replay costs from config, live prop setting) and L7 (fingerprint covers ops, live, symbols)."""
import json
import shutil
from pathlib import Path

import pytest

from algolab.backtest import validate as V
from algolab.framework import e2e as E

REPO = Path(__file__).resolve().parents[1]


def test_cost_model_reads_the_backtest_costs_and_scales_jpy_pairs():
    spreads, commission = E.cost_model(["EURUSD", "USDJPY"])
    costs = json.loads((REPO / "config" / "backtest.json").read_text())["costs"]
    assert spreads["EURUSD"] == pytest.approx(costs["spread"])
    assert spreads["USDJPY"] == pytest.approx(costs["spread"] * 100)     # 1.2 pips on JPY pairs
    assert commission == pytest.approx(costs["commission_per_lot"])


@pytest.fixture
def config_copy(tmp_path, monkeypatch):
    cfg = tmp_path / "config"
    cfg.mkdir()
    for name in ("backtest.json", "validation.json", "risk.json", "prop.json", "ops.json", "live.json"):
        shutil.copy(REPO / "config" / name, cfg / name)
    fw = tmp_path / "framework.json"
    shutil.copy(REPO / "config" / "framework.json", fw)
    monkeypatch.setattr(V, "ROOT", tmp_path)
    monkeypatch.setattr(V, "FRAMEWORK_CONFIG", fw)
    return cfg


def test_fingerprint_changes_when_ops_live_or_the_symbol_list_changes(config_copy):
    base = V.config_fingerprint()
    ops = json.loads((config_copy / "ops.json").read_text())
    ops["max_open_trades"] = 99
    (config_copy / "ops.json").write_text(json.dumps(ops))
    assert V.config_fingerprint() != base

    base2 = V.config_fingerprint()
    live = json.loads((config_copy / "live.json").read_text())
    live["max_tick_age_s"] = 999
    (config_copy / "live.json").write_text(json.dumps(live))
    assert V.config_fingerprint() != base2

    base3 = V.config_fingerprint()
    # The traded list is framework.json symbols (plan Phase 8). Enabling a symbol changes the whole-framework gate.
    fw = json.loads(V.FRAMEWORK_CONFIG.read_text())
    fw["symbols"] = [{"symbol": "EURUSD", "enabled": True, "source": "test"}]
    V.FRAMEWORK_CONFIG.write_text(json.dumps(fw))
    assert V.config_fingerprint() != base3
