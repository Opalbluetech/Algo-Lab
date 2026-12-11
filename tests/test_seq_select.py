"""seq_select: settings, ranking, entry construction, staging and data discovery.

Pure functions and temporary folders only. The replay itself is not run here (it takes seconds per candidate);
the scan is run separately. Nothing here touches the real config/, data/ or state/ folders."""
import json

import pytest

from algolab.framework import seq_select as S

ST = {"window": (0.54, 0.72), "combos": [("H4", "H1", "M15"), ("H1", "M15", "M5")], "top_symbols": 2,
      "min_trades": 30, "min_profit_factor": 1.2, "seed": 7}


def res(trades=50, net=100.0, pf=1.5, checks=True):
    return {"trades": trades, "net": net, "pf": pf, "checks_ok": checks}


def write_autotune(root, block):
    (root / "config").mkdir(parents=True, exist_ok=True)
    (root / "config" / "autotune.json").write_text(json.dumps({"seq_select": block}))


GOOD_BLOCK = {"window": [0.54, 0.72], "combos": [["H4", "H1", "M15"], ["M15", "M5", "M1"]],
              "top_symbols": 5, "min_trades": 30, "min_profit_factor": 1.2, "seed": 7}


# ---- settings ----------------------------------------------------------------------------------------

def test_settings_read_and_validate(tmp_path):
    write_autotune(tmp_path, GOOD_BLOCK)
    s = S.settings(tmp_path)
    assert s["window"] == (0.54, 0.72) and s["top_symbols"] == 5
    assert s["combos"][0] == ("H4", "H1", "M15")


def test_the_window_cannot_reach_the_sealed_tail(tmp_path):
    write_autotune(tmp_path, {**GOOD_BLOCK, "window": [0.5, 0.95]})
    with pytest.raises(S.SelectError, match="sealed"):
        S.settings(tmp_path)


def test_combo_must_strictly_descend(tmp_path):
    write_autotune(tmp_path, {**GOOD_BLOCK, "combos": [["H4", "H1", "H1"]]})
    with pytest.raises(S.SelectError, match="highest first"):
        S.settings(tmp_path)


def test_an_out_of_order_combo_is_refused(tmp_path):
    """M5/M15/M1 listed as M5 first is not mtf > htf > ltf (M15 is higher than M5). It must fail closed."""
    write_autotune(tmp_path, {**GOOD_BLOCK, "combos": [["M5", "M15", "M1"]]})
    with pytest.raises(S.SelectError):
        S.settings(tmp_path)


def test_missing_block_is_refused(tmp_path):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "autotune.json").write_text("{}")
    with pytest.raises(S.SelectError, match="no seq_select"):
        S.settings(tmp_path)


# ---- thresholds --------------------------------------------------------------------------------------

def test_pass_needs_trades_positive_net_pf_and_clean_checks():
    assert S.passes(res(), ST)
    assert not S.passes(res(trades=29), ST)
    assert not S.passes(res(net=0.0), ST)
    assert not S.passes(res(pf=1.1), ST)
    assert not S.passes(res(pf=None), ST)                 # no losses reported as None: not enough evidence
    assert not S.passes(res(checks=False), ST)
    assert not S.passes({"error": "no data"}, ST)


# ---- ranking -----------------------------------------------------------------------------------------

def test_select_keeps_the_best_symbols_per_strategy_by_profit_factor():
    kind = S.SEQ_TYPES[0]
    results = {
        (kind, "EURUSD", ("H4", "H1", "M15")): res(pf=1.6),
        (kind, "EURUSD", ("H1", "M15", "M5")): res(pf=2.0),        # EURUSD's best combo is this one
        (kind, "GBPUSD", ("H4", "H1", "M15")): res(pf=1.4),
        (kind, "USDJPY", ("H4", "H1", "M15")): res(pf=1.9),
    }
    chosen = S.select(results, ST)[kind]                          # top_symbols = 2
    assert [r["symbol"] for r in chosen] == ["EURUSD", "USDJPY"]
    assert chosen[0]["combo"] == ("H1", "M15", "M5")
    assert len(chosen) == 2


def test_failing_candidates_are_not_chosen_and_fewer_is_fine():
    kind = S.SEQ_TYPES[0]
    results = {(kind, "EURUSD", ("H4", "H1", "M15")): res(trades=5, pf=3.0),   # too few trades
               (kind, "GBPUSD", ("H4", "H1", "M15")): res(pf=1.3)}
    assert [r["symbol"] for r in S.select(results, ST)[kind]] == ["GBPUSD"]
    assert S.select({}, ST)[kind] == []                       # nothing passes: nothing is staged


def test_each_strategy_is_ranked_on_its_own():
    a, b = S.SEQ_TYPES[0], S.SEQ_TYPES[1]
    results = {(a, "EURUSD", ("H4", "H1", "M15")): res(pf=1.5),
               (b, "USDJPY", ("H4", "H1", "M15")): res(pf=1.9)}
    out = S.select(results, ST)
    assert [r["symbol"] for r in out[a]] == ["EURUSD"] and [r["symbol"] for r in out[b]] == ["USDJPY"]


# ---- entries and staging -----------------------------------------------------------------------------

def test_entries_are_disabled_keyed_and_carry_their_layers():
    kind = S.SEQ_TYPES[2]
    chosen = {kind: [{"symbol": "EURUSD", "combo": ("H1", "M15", "M5"), "res": res(pf=1.6)}]}
    (e,) = S.entries_for(chosen, ST)
    assert e["type"] == kind and e["symbol"] == "EURUSD" and e["enabled"] is False
    # combo ("H1", "M15", "M5") is listed highest first: mtf H1 > htf M15 > ltf M5
    assert e["params"] == {"htf": "M15", "mtf": "H1", "ltf": "M5", "atr_period": 14}
    p = e["params"]
    assert S.TimeFrame(p["mtf"]).seconds > S.TimeFrame(p["htf"]).seconds > S.TimeFrame(p["ltf"]).seconds
    assert "validation slice" in e["reason"]


def _fw(root, strategies):
    (root / "config").mkdir(parents=True, exist_ok=True)
    (root / "config" / "framework.json").write_text(json.dumps({"enabled": False, "timeframe": "M1",
                                                               "strategies": strategies}, indent=2))


def test_stage_appends_disabled_entries_and_keeps_existing_ones(tmp_path):
    gbp = {"type": "discovered", "enabled": True, "params": {"only_symbol": "GBPUSD", "genome": {"fam": "x"}}}
    _fw(tmp_path, [gbp])
    new = [{"type": S.SEQ_TYPES[0], "enabled": False, "symbol": "EURUSD", "params": {}, "reason": "r"}]
    added = S.stage(tmp_path, new)
    fw = json.loads((tmp_path / "config" / "framework.json").read_text())
    assert added == new
    assert fw["strategies"][0] == gbp                        # the live entry is untouched
    assert fw["strategies"][1]["symbol"] == "EURUSD" and fw["strategies"][1]["enabled"] is False
    assert (tmp_path / "config" / "framework.json.bak").exists()


def test_stage_skips_a_type_symbol_pair_already_present(tmp_path):
    _fw(tmp_path, [{"type": S.SEQ_TYPES[0], "enabled": False, "symbol": "EURUSD", "params": {}}])
    new = [{"type": S.SEQ_TYPES[0], "enabled": False, "symbol": "EURUSD", "params": {}}]
    assert S.stage(tmp_path, new) == []
    assert not (tmp_path / "config" / "framework.json.bak").exists()     # nothing added, nothing written


# ---- data discovery ----------------------------------------------------------------------------------

def test_only_symbols_with_every_needed_timeframe_are_listed(tmp_path):
    d = tmp_path / "data"
    d.mkdir()
    for tf in ("H4", "H1", "M15"):
        (d / f"EURUSD_{tf}.csv").write_text("x")
    for tf in ("H4", "H1"):                                  # GBPUSD lacks M15
        (d / f"GBPUSD_{tf}.csv").write_text("x")
    assert S.symbols_with_all_data(d, [("H4", "H1", "M15")]) == ["EURUSD"]
