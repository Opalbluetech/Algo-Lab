"""Cross-matrix promotion gates (discovery_promote): New Strategy Gate and New Symbol Gate.

All files live under pytest tmp_path. Nothing here touches the real config/, data/, reports/ or state/ folders.
The real replay path is covered by one smoke test on a synthetic CSV; the gate logic uses stubbed replay results."""
import copy
import json

import numpy as np
import pandas as pd
import pytest

from algolab import discovery_promote as DP
from algolab.framework import matrix as M

BASE = {"fam": "stochastic", "p": {"n": 17, "lo": 19}, "flt": "none", "fp": {},
        "sl": 3.92, "tp": 3.72, "hold": 500, "dir": 0, "ltf": "M15", "mtf": "H4", "htf": "H1",
        "mflt": "none", "mfp": {}, "hflt": "none", "hfp": {}}
CAND = {"fam": "hm_cross", "p": {"rsi_n": 6, "ema_n": 4, "inv": 1}, "flt": "none", "fp": {},
        "sl": 2.5, "tp": 4.0, "hold": 500, "dir": 1, "ltf": "M15", "mtf": "H4", "htf": "H1",
        "mflt": "none", "mfp": {}, "hflt": "none", "hfp": {}}
MATRIX_GATE = {"min_share": 1.0, "symbol_min_share": 1.0, "min_trades": 25, "min_pf": 1.15}


def cell(genome, symbol, enabled=True):
    return {"type": "discovered", "enabled": enabled,
            "params": {"timeframe": "M15", "count": 400, "only_symbol": symbol, "mtf": "H4", "htf": "H1",
                       "genome": {**genome, "symbol": symbol}}}


def make_root(tmp_path, strategies, candidates=None, symbols=None, gate=MATRIX_GATE):
    (tmp_path / "config").mkdir(parents=True, exist_ok=True)
    (tmp_path / "reports").mkdir(exist_ok=True)
    (tmp_path / "config" / "framework.json").write_text(json.dumps(
        {"enabled": False, "timeframe": "M1", "strategies": strategies}, indent=2))
    body = {"matrix_gate": gate} if gate is not None else {"window_dates": None}
    (tmp_path / "config" / "autotune.json").write_text(json.dumps(body))
    if candidates is not None:
        (tmp_path / "reports" / "discovery.json").write_text(json.dumps(
            {"generated_at": "2026-12-10T05:00:00", "candidates": candidates}))
    if symbols is not None:
        (tmp_path / "config" / "symbols.json").write_text(json.dumps({"forex": symbols}))
    return tmp_path


def cand_record(symbol="EURUSD"):
    return {"symbol": symbol, "tf": "M15", "score": 50.0, "trades": 120, "desc": "x",
            "genome": {**CAND, "symbol": symbol}, "test": {"pf": 1.4}}


def stub_eval(monkeypatch, fail=(), error=()):
    """Replay stub: every item passes unless named in `fail` (weak numbers) or `error` (cannot be replayed)."""
    calls = []

    def fake(root, genome, ltf, symbol):
        calls.append(symbol)
        if symbol in error:
            return {"error": "no data"}
        if symbol in fail:
            return {"n": 3, "exp": -0.1, "pf": 0.5}
        return {"n": 100, "exp": 0.2, "pf": 1.6}
    monkeypatch.setattr(DP, "eval_on_symbol", fake)
    return calls


# ---- pure decision -------------------------------------------------------------------------------

def test_default_share_is_all_items():
    ok = {"n": 100, "exp": 0.1, "pf": 2.0}
    assert DP.gate_decision({"A": ok, "B": ok}, 1.0, 25, 1.15)["passed"]
    d = DP.gate_decision({"A": ok, "B": {"n": 3, "exp": 0.1, "pf": 2.0}}, 1.0, 25, 1.15)
    assert not d["passed"] and set(d["failed"]) == {"B"}


def test_share_rounds_up_to_whole_items():
    ok = {"n": 100, "exp": 0.1, "pf": 2.0}
    bad = {"error": "x"}
    five = {f"S{i}": ok for i in range(4)} | {"S4": ok}
    assert DP.gate_decision(five, 0.8, 25, 1.15)["need"] == 4
    four_pass = {**five, "S3": bad}
    assert DP.gate_decision(four_pass, 0.8, 25, 1.15)["passed"]           # 4 of 5 >= 80%
    three_pass = {**four_pass, "S2": bad}
    assert not DP.gate_decision(three_pass, 0.8, 25, 1.15)["passed"]      # 3 of 5 < 80%


def test_empty_gate_refuses():
    with pytest.raises(DP.PromoteError, match="nothing to test"):
        DP.gate_decision({}, 1.0, 25, 1.15)


def test_failure_reasons_are_specific():
    res = {"A": {"n": 10, "exp": 0.1, "pf": 2.0}, "B": {"n": 50, "exp": 0.0, "pf": 2.0},
           "C": {"n": 50, "exp": 0.1, "pf": 1.0}, "D": {"error": "no data"}}
    failed = DP.gate_decision(res, 1.0, 25, 1.15)["failed"]
    assert "10 trades" in failed["A"] and "expectancy" in failed["B"]
    assert "pf 1.00" in failed["C"] and failed["D"] == "no data"


def test_gate_settings_reads_config_and_refuses_bad_values(tmp_path):
    root = make_root(tmp_path, [], gate=MATRIX_GATE)
    assert DP.gate_settings(root) == MATRIX_GATE
    root2 = make_root(tmp_path / "b", [], gate={**MATRIX_GATE, "min_share": 0.0})
    with pytest.raises(DP.PromoteError, match="min_share"):
        DP.gate_settings(root2)
    root3 = make_root(tmp_path / "c", [], gate=None)
    with pytest.raises(DP.PromoteError, match="no matrix_gate block"):
        DP.gate_settings(root3)


def test_gate_reads_only_the_validation_slice():
    assert DP.GATE_SLICE == "val"                         # the sealed hold-out is never spent by these gates


# ---- real replay path ----------------------------------------------------------------------------

def _write_m15(root, symbol, n=30000):
    (root / "data").mkdir(exist_ok=True)
    rng = np.random.default_rng(1)
    close = 1.1 + np.cumsum(rng.normal(0, 0.0005, n))
    idx = pd.date_range("2024-01-01", periods=n, freq="15min")
    df = pd.DataFrame({"time": idx.strftime("%Y-%m-%d %H:%M:%S"), "open": close, "high": close + 0.0004,
                       "low": close - 0.0004, "close": close})
    df.to_csv(root / "data" / f"{symbol}_M15.csv", index=False)
    s = pd.Series(close, index=idx)
    for tf, rule in (("H1", "1h"), ("H4", "4h")):
        r = s.resample(rule).ohlc().dropna()
        out = pd.DataFrame({"time": r.index.strftime("%Y-%m-%d %H:%M:%S"), "open": r["open"], "high": r["high"],
                            "low": r["low"], "close": r["close"]})
        out.to_csv(root / "data" / f"{symbol}_{tf}.csv", index=False)


def test_eval_on_symbol_fails_closed_without_data(tmp_path):
    root = make_root(tmp_path, [])
    res = DP.eval_on_symbol(root, CAND, "M15", "GBPUSD")
    assert "error" in res                                  # no CSV files: the item does not pass


def test_eval_on_symbol_runs_the_real_replay_on_a_csv(tmp_path):
    root = make_root(tmp_path, [])
    _write_m15(root, "GBPUSD")
    res = DP.eval_on_symbol(root, dict(CAND), "M15", "GBPUSD")
    assert "error" not in res, res                         # the factory replay ran without raising
    assert set(res) == {"n", "exp", "pf"} and res["n"] >= 0


# ---- New Strategy Gate ---------------------------------------------------------------------------

def test_strategy_gate_stages_disabled_cells_across_active_symbols(tmp_path, monkeypatch):
    root = make_root(tmp_path, [cell(BASE, "GBPUSD")], candidates=[cand_record("EURUSD")])
    before = json.loads((root / "config" / "framework.json").read_text())
    calls = stub_eval(monkeypatch)
    DP.promote(root, 1)
    fw = json.loads((root / "config" / "framework.json").read_text())
    assert sorted(calls) == ["EURUSD", "GBPUSD"]          # active symbol plus the candidate's own
    assert fw["strategies"][0] == before["strategies"][0]  # the live GBPUSD entry is untouched
    assert fw["enabled"] is False and fw["timeframe"] == "M1"
    new = fw["strategies"][1:]
    assert sorted(M.col_key(e) for e in new) == ["EURUSD", "GBPUSD"]
    assert all(e["enabled"] is False for e in new)
    assert (root / "config" / "framework.json.bak").exists()


def test_strategy_gate_refuses_at_full_share_and_writes_nothing(tmp_path, monkeypatch):
    root = make_root(tmp_path, [cell(BASE, "GBPUSD")], candidates=[cand_record("EURUSD")])
    before = (root / "config" / "framework.json").read_bytes()
    stub_eval(monkeypatch, fail=("GBPUSD",))
    with pytest.raises(DP.PromoteError, match="new-strategy gate"):
        DP.promote(root, 1)
    assert (root / "config" / "framework.json").read_bytes() == before
    assert not (root / "config" / "framework.json.bak").exists()


def test_strategy_gate_80_percent_passes_with_one_failure_of_six(tmp_path, monkeypatch):
    actives = ["GBPUSD", "USDJPY", "XAUUSD", "AUDUSD", "USDCAD"]
    strategies = [cell(BASE, s) for s in actives]
    gate = {**MATRIX_GATE, "min_share": 0.8}
    root = make_root(tmp_path / "ok", strategies, candidates=[cand_record("EURUSD")], gate=gate)
    stub_eval(monkeypatch, fail=("USDJPY",))              # 5 of 6 pass, 80% of 6 needs 5
    DP.promote(root, 1)
    fw = json.loads((root / "config" / "framework.json").read_text())
    assert sorted(M.col_key(e) for e in fw["strategies"][len(strategies):]) == sorted(actives + ["EURUSD"])
    root2 = make_root(tmp_path / "bad", strategies, candidates=[cand_record("EURUSD")], gate=gate)
    stub_eval(monkeypatch, fail=("USDJPY", "XAUUSD"))     # 4 of 6 pass < 5
    with pytest.raises(DP.PromoteError, match="new-strategy gate"):
        DP.promote(root2, 1)


def test_strategy_gate_refuses_a_strategy_already_on_another_symbol(tmp_path, monkeypatch):
    root = make_root(tmp_path, [cell(CAND, "GBPUSD")], candidates=[cand_record("EURUSD")])
    stub_eval(monkeypatch)
    with pytest.raises(DP.PromoteError, match="already"):
        DP.promote(root, 1)


# ---- New Symbol Gate -----------------------------------------------------------------------------

def test_symbol_gate_needs_the_symbol_list(tmp_path, monkeypatch):
    root = make_root(tmp_path, [cell(BASE, "GBPUSD")])
    stub_eval(monkeypatch)
    with pytest.raises(DP.PromoteError, match="missing file"):
        DP.promote_symbol(root, "EURUSD")


def test_symbol_gate_refuses_a_symbol_not_offered(tmp_path, monkeypatch):
    root = make_root(tmp_path, [cell(BASE, "GBPUSD")], symbols=["EURUSD"])
    stub_eval(monkeypatch)
    with pytest.raises(DP.PromoteError, match="not in config/symbols.json"):
        DP.promote_symbol(root, "USDJPY")


def test_symbol_gate_stages_only_on_active_rows(tmp_path, monkeypatch):
    strategies = [cell(BASE, "GBPUSD"), cell(CAND, "GBPUSD"),
                  cell({**BASE, "sl": 1.0}, "GBPUSD", enabled=False)]     # third row is not active
    root = make_root(tmp_path, strategies, symbols=["EURUSD"])
    calls = stub_eval(monkeypatch)
    res = DP.promote_symbol(root, "EURUSD")
    fw = json.loads((root / "config" / "framework.json").read_text())
    assert res["staged_cells"] == 2 and len(calls) == 2
    new = fw["strategies"][3:]
    assert [M.col_key(e) for e in new] == ["EURUSD", "EURUSD"]
    assert all(e["enabled"] is False for e in new)
    assert fw["strategies"][:3] == strategies               # existing cells untouched


def test_symbol_gate_refuses_when_one_strategy_fails(tmp_path, monkeypatch):
    strategies = [cell(BASE, "GBPUSD"), cell(CAND, "GBPUSD")]
    root = make_root(tmp_path, strategies, symbols=["EURUSD"])
    before = (root / "config" / "framework.json").read_bytes()

    def one_row_fails(root_, genome, ltf, symbol):
        return {"n": 3, "exp": -1, "pf": 0.1} if genome["fam"] == "hm_cross" else {"n": 99, "exp": 1, "pf": 2}
    monkeypatch.setattr(DP, "eval_on_symbol", one_row_fails)
    with pytest.raises(DP.PromoteError, match="new-symbol gate"):
        DP.promote_symbol(root, "EURUSD")
    assert (root / "config" / "framework.json").read_bytes() == before


def test_symbol_gate_refuses_a_symbol_that_already_has_cells(tmp_path, monkeypatch):
    root = make_root(tmp_path, [cell(BASE, "GBPUSD"), cell(BASE, "EURUSD", enabled=False)], symbols=["EURUSD"])
    stub_eval(monkeypatch)
    with pytest.raises(DP.PromoteError, match="already has matrix cells"):
        DP.promote_symbol(root, "EURUSD")


def test_symbol_gate_refuses_with_no_active_rows(tmp_path, monkeypatch):
    root = make_root(tmp_path, [cell(BASE, "GBPUSD", enabled=False)], symbols=["EURUSD"])
    stub_eval(monkeypatch)
    with pytest.raises(DP.PromoteError, match="no active strategy rows"):
        DP.promote_symbol(root, "EURUSD")
