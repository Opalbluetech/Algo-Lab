"""Autotuner (restored for the ported strategies): backtest, optimizer and feedback loop only.

The tuner is tested with a small test strategy on synthetic data, so no MT5, no real history and no seq_*
strategy is needed. Every test that writes uses a temp framework file, a temp reports folder and a temp state."""
import json

import numpy as np
import pandas as pd
import pytest

from algolab.backtest import validate
from algolab.framework import e2e
from algolab.framework.strategies import registry
from algolab.framework.strategies.base import Strategy
from algolab.ml import features as F
from algolab.ml import model as M
from algolab.ops import alerts
from algolab.ops import state as ops_state
from algolab.optimize import autotune as AT


class EverySignal(Strategy):
    """Test strategy: a BUY/SELL every `every` closed bars, with ATR stop and target."""
    name = "test_every"
    seen: list = []

    def __init__(self, symbol, timeframe="M5", count=300, every=20, **params):
        super().__init__(symbol, timeframe, count, every=every, **params)
        EverySignal.seen.append(every)
        self.every = every

    def signal(self, df):
        n = len(df)
        if n < 40 or n % self.every:
            return None
        px = float(df["close"].iloc[-2])
        atr = float((df["high"] - df["low"]).iloc[-30:-1].mean())
        side = "BUY" if (n // self.every) % 2 == 0 else "SELL"
        sign = 1 if side == "BUY" else -1
        return {"side": side, "sl": px - sign * atr * 1.5, "tp": px + sign * atr * 3.0, "sl_dist": atr * 1.5}


@pytest.fixture
def dummy(monkeypatch):
    EverySignal.seen.clear()
    monkeypatch.setattr(registry, "load", lambda name: EverySignal)
    monkeypatch.setattr(alerts, "send", lambda *a, **k: True)
    return EverySignal


def fw_cfg(every=20, ml=None):
    entry = {"type": "test_every", "enabled": False, "params": {"every": every}}
    if ml is not None:
        entry["ml_threshold"] = ml
    return {"enabled": False, "timeframe": "M5", "max_open": 3, "risk_per_trade": 0.005, "max_lots": 0.5,
            "magic": 20262002, "deviation_points": 20, "max_spread_atr": 0.25, "max_margin_use": 0.5,
            "entry_gate": {"enabled": False}, "strategies": [entry]}


def synth_frame(n=2000, seed=7):
    rng = np.random.default_rng(seed)
    close = 1.10 + np.cumsum(rng.normal(0, 0.0008, n))
    open_ = np.r_[close[0], close[:-1]]
    high = np.maximum(open_, close) + rng.uniform(0, 0.0006, n)
    low = np.minimum(open_, close) - rng.uniform(0, 0.0006, n)
    idx = pd.date_range("2024-01-01", periods=n, freq="5min")
    return pd.DataFrame({"open": open_, "high": high, "low": low, "close": close}, index=idx)


# ---- replay window and parameter override (framework/e2e.py) ----

def test_window_keeps_warmup_bars_before_the_cut():
    full = e2e.build_window(["EURUSD"], 2000, 1, None, tfs=("M5",), window=(0.0, 1.0), warm=0)
    part = e2e.build_window(["EURUSD"], 2000, 1, None, tfs=("M5",), window=(0.5, 1.0), warm=100)
    assert part.start == full.index[1000]
    assert part.index[100] == full.index[1000]
    assert part.index[0] == full.index[900]


def test_window_bounds_must_be_ordered():
    for bad in [(0.6, 0.5), (0.5, 0.5), (-0.1, 0.5), (0.5, 1.2)]:
        with pytest.raises(ValueError):
            e2e.build_window(["EURUSD"], 500, 1, None, tfs=("M5",), window=bad, warm=0)


def test_window_clock_and_higher_timeframe_end_together():
    w = e2e.build_window(["EURUSD"], 2000, 1, None, tfs=("M5", "M15"), window=(0.0, 0.5), warm=0)
    assert w.per["EURUSD"]["M15"].index.max() <= w.index.max()


def test_strategy_param_override_reaches_the_strategy(dummy):
    rep = e2e.run_e2e(["EURUSD"], bars=800, seed=3, data_dir=None, prop_enabled=False,
                      framework_cfg=fw_cfg(every=20), strategy_types=("test_every",),
                      strategy_params={"test_every": {"every": 37}})
    assert 37 in dummy.seen and 20 not in dummy.seen
    assert rep["framework_closures"] is not None


# ---- trade records and features ----

def test_trade_log_converts_to_signal_time_one_clock_bar_before_entry():
    tr = AT.to_trades([{"symbol": "EURUSD", "entry_time": "2026-01-05 01:00:00", "pnl": 1.0, "reason": "TP"}],
                      clock_seconds=300)
    assert tr.loc[0, "signal_time"] == pd.Timestamp("2026-01-05 00:55:00")
    assert tr.loc[0, "entry_time"] == pd.Timestamp("2026-01-05 01:00:00")


def test_features_have_no_lookahead():
    df = synth_frame(600)
    full = F.build(df)
    t = 400
    prefix = F.build(df.iloc[:t + 1])
    assert np.allclose(full.iloc[t][F.FEATURES].to_numpy(dtype=float),
                       prefix.iloc[t][F.FEATURES].to_numpy(dtype=float), equal_nan=True)


def test_dataset_aligns_features_to_trades():
    df = synth_frame()
    tr = AT.to_trades([{"symbol": "TEST", "entry_time": str(df.index[500]), "pnl": 1.0, "reason": "TP"},
                       {"symbol": "TEST", "entry_time": str(df.index[900]), "pnl": -1.0, "reason": "SL"}],
                      clock_seconds=300)
    X, y = M.dataset(tr, {"TEST": F.build(df)})
    assert list(X.columns) == F.FEATURES and len(X) == len(y) == 2


# ---- split, gate, rules ----

def test_search_holdout_and_sealed_windows_are_disjoint_and_ordered():
    w = AT.windows({"train_frac": 0.7, "sealed_frac": 0.1})
    assert w["search"] == (0.0, 0.7)
    assert w["holdout"] == (0.7, 0.9)
    assert w["sealed"] == (0.9, 1.0)


def test_better_rule():
    cfg = {"min_improvement_pct": 10}
    assert AT._better({"expectancy": 12.0}, {"expectancy": 10.0}, cfg)
    assert not AT._better({"expectancy": 10.5}, {"expectancy": 10.0}, cfg)
    assert AT._better({"expectancy": 1.0}, {"expectancy": -2.0}, cfg)


def test_gate_rejects_small_holdout():
    ok, reasons = AT._gate({"trades": 5, "expectancy": 3.0, "profit_factor": 2.0},
                           {"min_holdout_trades": 60, "min_profit_factor": 1.2})
    assert not ok and any("holdout trades" in r for r in reasons)


def test_apply_needs_approval_or_auto_and_a_fresh_holdout():
    assert AT.decide_apply(better=True, exhausted=False, auto_apply=False, approve=True)
    assert AT.decide_apply(better=True, exhausted=False, auto_apply=True, approve=False)
    assert not AT.decide_apply(better=True, exhausted=False, auto_apply=False, approve=False)
    assert not AT.decide_apply(better=True, exhausted=True, auto_apply=True, approve=True)
    assert not AT.decide_apply(better=False, exhausted=False, auto_apply=True, approve=True)


def test_holdout_ledger_counts_per_window():
    key = "hold=2024-06-01T00:00:00"
    assert AT._ledger_uses(key) == 0
    assert AT._ledger_bump(key) == 1
    assert AT._ledger_bump(key) == 2
    assert AT._ledger_uses(key) == 2


# ---- configuration: the tuner needs an explicit target and real history ----

def test_tuner_refuses_when_no_strategy_is_chosen(monkeypatch):
    monkeypatch.setattr(AT, "_cfg", lambda: {"strategy_type": None})
    with pytest.raises(ValueError, match="strategy_type"):
        AT.run_autotune()


def test_tuner_refuses_a_strategy_missing_from_framework_config(tmp_path, monkeypatch):
    fw = tmp_path / "framework.json"
    fw.write_text(json.dumps(fw_cfg()))
    monkeypatch.setattr(AT, "FW_CONFIG", fw)
    monkeypatch.setattr(AT, "_cfg", lambda: {"strategy_type": "nope"})
    with pytest.raises(ValueError, match="not in config/framework.json"):
        AT.run_autotune()


def test_tuner_refuses_synthetic_data_unless_the_test_flag_is_set(dummy, tmp_path, monkeypatch):
    fw = tmp_path / "framework.json"
    fw.write_text(json.dumps(fw_cfg()))
    monkeypatch.setattr(AT, "FW_CONFIG", fw)
    monkeypatch.setattr(AT, "_cfg", lambda: {**TEST_CFG, "allow_synthetic": False})
    monkeypatch.setattr(AT, "DATA_DIR", tmp_path / "no_data")
    monkeypatch.setattr(AT, "SYMBOLS", lambda: ["EURUSD"])
    with pytest.raises(ValueError, match="real history"):
        AT.run_autotune()


# ---- framework parameter file: write, backup and restore ----

def test_framework_params_write_and_restore(tmp_path, monkeypatch):
    fw = tmp_path / "framework.json"
    fw.write_text(json.dumps(fw_cfg(every=20)))
    monkeypatch.setattr(AT, "FW_CONFIG", fw)
    backup = AT.write_strategy("test_every", {"every": 11}, ml_threshold=0.55, reason="test")
    cur = json.loads(fw.read_text())["strategies"][0]
    assert cur["params"]["every"] == 11 and cur["ml_threshold"] == 0.55
    AT.restore_strategy(backup)
    restored = json.loads(fw.read_text())["strategies"][0]
    assert restored["params"]["every"] == 20 and "ml_threshold" not in restored


def test_write_keeps_other_framework_keys(tmp_path, monkeypatch):
    fw = tmp_path / "framework.json"
    cfg = fw_cfg(every=20)
    cfg["magic"] = 4242
    fw.write_text(json.dumps(cfg))
    monkeypatch.setattr(AT, "FW_CONFIG", fw)
    AT.write_strategy("test_every", {"every": 9}, ml_threshold=0.0, reason="test")
    assert json.loads(fw.read_text())["magic"] == 4242


# ---- the tuner end to end on synthetic data (no approval: nothing may change) ----

TEST_CFG = {
    "seed": 1, "n_trials": 3, "train_frac": 0.7, "inner_fit_frac": 0.6, "min_eval_trades": 1,
    "min_holdout_trades": 1, "min_profit_factor": 0.0, "min_improvement_pct": 10, "sealed_frac": 0.1,
    "max_holdout_uses": 3, "auto_apply": False, "strategy_type": "test_every", "allow_synthetic": True,
    "synthetic_bars": 1500,
    "search_space": {"every": {"type": "int", "low": 5, "high": 40},
                     "ml_threshold": {"type": "categorical", "choices": [0.0]}},
}


@pytest.fixture
def tuner(dummy, tmp_path, monkeypatch):
    fw = tmp_path / "framework.json"
    fw.write_text(json.dumps(fw_cfg(every=20)))
    monkeypatch.setattr(AT, "FW_CONFIG", fw)
    monkeypatch.setattr(AT, "REPORTS", tmp_path / "reports")
    monkeypatch.setattr(AT, "_cfg", lambda: dict(TEST_CFG))
    monkeypatch.setattr(AT, "DATA_DIR", tmp_path / "no_data")
    monkeypatch.setattr(AT, "SYMBOLS", lambda: ["EURUSD"])
    return fw


def test_run_without_approval_changes_no_live_setting(tuner):
    before = tuner.read_bytes()
    res = AT.run_autotune(approve=False)
    assert res["applied"] is False
    assert tuner.read_bytes() == before
    assert (AT.REPORTS / "autotune_latest.json").exists()
    assert res["holdout_uses"] == 1


def test_untrusted_replay_fails_the_trial(dummy, monkeypatch):
    monkeypatch.setattr(AT, "run_e2e", lambda *a, **k: {"passed": False, "trade_log": [], "checks": []})
    data = AT.window_data(["EURUSD"], ("M5",), (0.0, 1.0), 0, None, True, 600, 1)
    assert AT.run_trades({"every": 10}, fw_cfg(), "test_every", data) is None


# ---- commit: a candidate is written, the model saved, and formal validation decides the outcome ----

def test_failed_formal_validation_restores_framework_and_model(tmp_path, monkeypatch):
    fw = tmp_path / "framework.json"
    fw.write_text(json.dumps(fw_cfg(every=20)))
    model_file = tmp_path / "trade_filter.joblib"
    model_file.write_bytes(b"old model")
    monkeypatch.setattr(AT, "FW_CONFIG", fw)
    monkeypatch.setattr(M, "MODEL_FILE", model_file)
    monkeypatch.setattr(validate, "REPORT", tmp_path / "validation.json")
    monkeypatch.setattr(validate, "FRAMEWORK_CONFIG", fw)
    monkeypatch.setattr(AT, "run_validation", lambda: {"passed": False, "reasons": ["forced failure"]})
    old_fw = fw.read_bytes()
    res = AT.commit_candidate("test_every", {"every": 9}, 0.0, None)
    assert res["applied"] is False and res["rolled_back"] is True
    assert fw.read_bytes() == old_fw
    assert model_file.read_bytes() == b"old model"
    assert any("formal validation failed" in r for r in res["reasons"])


def test_cli_exposes_optimize_and_sealed():
    from algolab import cli
    assert "optimize" in cli.COMMANDS and "sealed" in cli.COMMANDS


def test_autotune_panel_reports_best_trial_and_pending_candidate(tmp_path, monkeypatch):
    from algolab.dashboard import panels
    assert panels.autotune(tmp_path)["ran"] is False
    (tmp_path / "reports").mkdir()
    (tmp_path / "reports" / "autotune_latest.json").write_text(json.dumps({
        "applied": False, "rolled_back": False, "reasons": ["awaiting approval"],
        "trials": [{"number": 0, "score": 1.5, "trades": 40, "every": 9},
                   {"number": 1, "score": 3.0, "trades": 55, "every": 12, "ml_threshold": 0.55}]}))
    monkeypatch.setattr(panels.st, "read_json", lambda name, default=None: (
        {"params": {"every": 12}, "ml_threshold": 0.55} if name == "pending_candidate.json" else default))
    out = panels.autotune(tmp_path)
    assert out["ran"] and out["trials"] == 2
    assert out["best"] == {"score": 3.0, "trades": 55, "every": 12, "ml_threshold": 0.55}
    assert out["pending"]["ml_threshold"] == 0.55
