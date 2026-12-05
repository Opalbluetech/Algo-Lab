# RETIRED (Phase 1): autotune, sealed tail and legacy validation.
"""Regression tests for the audit findings. Each test pins one specific failure that was found in the code."""
import asyncio
import json
import os
import sys
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from algolab.framework import Bot, ForexSymbol
from algolab.framework.strategies.base import Strategy
from algolab.hilega_milega import atr as hm_atr
from algolab.hilega_milega import ema, hilega_milega_rsi
from algolab.live import adapter as A
from algolab.live import framework_runner as FR
from algolab.live import positions
from algolab.ops import journal, risk
from algolab.ops import alerts
from algolab.ops import state as ops_state
import importlib
E = importlib.import_module("algolab.signals.engulfing")   # the package re-exports a function of the same name
from algolab.backtest import engine
from algolab.backtest.engine import Costs, Params, run_backtest

sys.path.insert(0, os.path.dirname(__file__))
from test_adapter_contract import fake_mt5  # noqa: E402


def test_fingerprint_changes_when_an_enabled_strategy_changes(tmp_path, monkeypatch):
    from algolab.backtest import validate as V
    before = V.config_fingerprint()
    fw = json.loads((V.FRAMEWORK_CONFIG).read_text())
    fw["strategies"][0]["enabled"] = not fw["strategies"][0].get("enabled", True)
    monkeypatch.setattr(V, "FRAMEWORK_CONFIG", tmp_path / "framework.json")
    (tmp_path / "framework.json").write_text(json.dumps(fw))
    assert V.config_fingerprint() != before


def test_framework_replay_refuses_missing_real_data(tmp_path, monkeypatch):
    from algolab.backtest import validate as V
    fw = {"enabled": True, "strategies": [{"type": "ocl", "enabled": True, "params": {}}]}
    path = tmp_path / "framework.json"
    path.write_text(json.dumps(fw))
    monkeypatch.setattr(V, "FRAMEWORK_CONFIG", path)
    monkeypatch.setattr(V, "ROOT", tmp_path)                  # no data folder at all
    monkeypatch.setattr(V, "load_profile_symbols", lambda: ["EURUSD"])
    res = V.framework_replay({})
    assert res["passed"] is False and "missing" in res["reasons"][0]


# ---------- H8: no unattended parameter change ----------

def test_candidate_is_not_applied_without_approval():
    from algolab.optimize.autotune import decide_apply
    assert decide_apply(better=True, exhausted=False, auto_apply=False, approve=False) is False


def test_candidate_applies_only_with_approval_or_explicit_auto_setting():
    from algolab.optimize.autotune import decide_apply
    assert decide_apply(True, False, False, True) is True
    assert decide_apply(True, False, True, False) is True
    assert decide_apply(True, True, True, True) is False      # holdout exhausted: never


def test_autotune_config_defaults_to_manual_approval():
    cfg = json.loads(open(os.path.join(os.path.dirname(__file__), "..", "config", "autotune.json")).read())
    assert cfg["auto_apply"] is False


# ---------- H8: selection corrects for multiple comparisons and ignores unknown P&L ----------

def test_framework_replay_runs_on_real_csv_files_and_reports_trades(tmp_path, monkeypatch):
    from algolab.backtest import validate as V
    _write_csvs(tmp_path / "data", ["EURUSD"])
    fw = {"enabled": True, "strategies": [{"type": "scalp", "enabled": True, "params": {"ema_fast": 8, "ema_slow": 21,
                                                                         "rsi_n": 14, "atr_n": 14,
                                                                         "sl_mult": 1.5, "tp_mult": 3.0,
                                                                         "rsi_low": 40, "rsi_high": 60}}]}
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "framework.json").write_text(json.dumps(fw))
    monkeypatch.setattr(V, "ROOT", tmp_path)
    monkeypatch.setattr(V, "FRAMEWORK_CONFIG", tmp_path / "config" / "framework.json")
    monkeypatch.setattr(V, "load_profile_symbols", lambda: ["EURUSD"])
    res = V.framework_replay({"framework_replay_bars": 900, "framework_min_trades": 10**6})
    assert str(res["data"]).startswith("CSV")         # real files were used, not synthetic data
    assert res["types"] == ["scalp"]
    assert res["passed"] is False                     # thresholds too strict on purpose: it must say why
    assert any("replay produced" in r for r in res["reasons"])


def test_run_validation_writes_a_report_bound_to_the_fingerprint(tmp_path, monkeypatch):
    from algolab.backtest import validate as V
    monkeypatch.setattr(V, "REPORT", tmp_path / "reports" / "validation.json")
    monkeypatch.setattr(V, "framework_replay", lambda cfg, keep_fraction=1.0: {"passed": True, "reasons": ["replay gates passed"],
                                                           "types": [], "trades": 0, "net": 0.0,
                                                           "profit_factor": None, "data": "CSV"})
    monkeypatch.setattr(V, "load_all", lambda htf: {"EURUSD": ohlc(random_walk(900, 21))})
    res = V.run_validation()
    saved = json.loads((tmp_path / "reports" / "validation.json").read_text())
    assert saved["fingerprint"] == V.config_fingerprint()
    assert res["passed"] == saved["passed"]


def test_validation_never_reads_the_sealed_tail(tmp_path, monkeypatch):
    from algolab.backtest import validate as V
    seen = {}
    monkeypatch.setattr(V, "REPORT", tmp_path / "validation.json")
    monkeypatch.setattr(V, "load_all", lambda htf: {"EURUSD": ohlc(random_walk(1000, 22))})

    def fake_replay(cfg, keep_fraction=1.0):
        seen["keep"] = keep_fraction
        return {"passed": True, "reasons": ["replay gates passed"], "types": [], "trades": 0,
                "net": 0.0, "profit_factor": None, "data": "CSV"}
    monkeypatch.setattr(V, "framework_replay", fake_replay)
    captured = {}
    orig_validate = V.validate

    def spy(dfs, p, c, cfg):
        captured["len"] = len(dfs["EURUSD"])
        return orig_validate(dfs, p, c, cfg)
    monkeypatch.setattr(V, "validate", spy)
    V.run_validation()
    keep = 1.0 - V.sealed_fraction()
    assert seen["keep"] == pytest.approx(keep)
    assert captured["len"] == int(1000 * keep)                  # the last 10% is not in the data


def test_partial_close_keeps_the_position_and_reduces_its_volume(monkeypatch):
    import test_live_ocl as T
    ad = T.FakeAdapter()
    T.open_position(ad)
    ad.candles_by_tf = {"M5": T.ltf_closed_then_forming(T.ENTRY_BAR, (1.090, 1.091, 1.070, 1.077)),
                        "M15": T.htf_closed(1.09)}

    def partial(*a, **k):
        raise A.PartialClose("partial", remaining=0.2)
    ad.close_position = partial
    tracked = T.tracked_one()
    events = asyncio.run(positions.manage(ad, tracked, magic=20262002, deviation=20))
    assert events == []                                         # still open, nothing closed
    assert tracked["1"]["volume"] == pytest.approx(0.2)


# ---------- C5 / H5: the cycle lock and atomic writes ----------

