"""Phase 7 acceptance: three timeframes per genome, MTF > HTF > LTF (docs/DISCOVERY_SYMBOL_GENE_PLAN.md, 5b).

Synthetic CSVs only. The owner's pool is M5, M15, H1, H4, D1.
"""
import json
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from algolab import discovery_factory as df_mod
from algolab.discovery_factory import (AlignedInd, Data, Engine, TFSpace, align_pos, live_compatible, main,
                                       random_genome, mutate, crossover, nudge, local_opt, repair,
                                       shared_window, tf_hierarchy_ok, valid_genome, _check_tf_genes)

POOL = ["M5", "M15", "H1", "H4", "D1"]
FW = np.ones(len(df_mod.FAM_NAMES)) / len(df_mod.FAM_NAMES)


def _full_avail(syms=("EURUSD", "GBPUSD")):
    return {s: set(POOL) for s in syms}


def _tf_genome(rng, tfs, syms):
    return random_genome(rng, FW, syms, None, tfs)


# ---- hierarchy and pairs ------------------------------------------------------------------------

def test_hierarchy_is_mtf_above_htf_above_ltf():
    assert tf_hierarchy_ok("M15", "H4", "H1")                 # MTF = H4, HTF = H1, LTF = M15
    assert not tf_hierarchy_ok("M15", "H1", "H4")             # inverted
    assert not tf_hierarchy_ok("M15", "H1", "H1")             # equal
    assert not tf_hierarchy_ok("H1", "H1", "M15")             # HTF not above LTF


def test_pairs_for_each_ltf_follow_the_hierarchy():
    t = TFSpace("M15", POOL, _full_avail())
    assert set(t.pairs) == {("H4", "H1"), ("D1", "H1"), ("D1", "H4")}
    assert set(TFSpace("H1", POOL, _full_avail()).pairs) == {("D1", "H4")}
    assert len(TFSpace("M5", POOL, _full_avail()).pairs) == 6          # every ordered pair of the four above


def test_symbol_missing_a_file_is_dropped_for_that_pair_only_and_reported():
    avail = {"EURUSD": {"M15", "H1", "H4"}, "GBPUSD": {"M15", "H1"}}   # GBPUSD has no H4
    t = TFSpace("M15", ["M15", "H1", "H4"], avail)
    assert t.pairs == [("H4", "H1")]
    assert t.pair_symbols("H4", "H1") == ["EURUSD"]
    assert t.dropped("H4", "H1") == ["GBPUSD"]
    assert any("dropped symbols ['GBPUSD']" in line for line in t.report())


def test_repair_and_valid_genome_refuse_an_inverted_pair():
    rng = np.random.default_rng(1)
    tfs = TFSpace("M15", POOL, _full_avail())
    g = _tf_genome(rng, tfs, ["EURUSD", "GBPUSD"])
    bad = {**g, "mtf": "H1", "htf": "H4"}
    with pytest.raises(ValueError, match="hierarchy"):
        repair(dict(bad))
    with pytest.raises(ValueError, match="hierarchy"):
        _check_tf_genes(dict(bad))
    assert not valid_genome(bad, ["EURUSD", "GBPUSD"], tfs)


def test_genome_without_all_three_timeframes_is_invalid_in_a_multi_run():
    rng = np.random.default_rng(2)
    tfs = TFSpace("M15", POOL, _full_avail())
    g = _tf_genome(rng, tfs, ["EURUSD", "GBPUSD"])
    assert not valid_genome({k: v for k, v in g.items() if k != "htf"}, ["EURUSD", "GBPUSD"], tfs)


# ---- generators: every genome valid, every child valid -------------------------------------------

def test_population_mutation_and_crossover_always_keep_the_hierarchy_and_symbols():
    syms = ["EURUSD", "GBPUSD"]
    tfs = TFSpace("M15", POOL, _full_avail())
    rng = np.random.default_rng(3)
    pop = [_tf_genome(rng, tfs, syms) for _ in range(1000)]
    assert all(valid_genome(g, syms, tfs) for g in pop)
    assert len({(g["mtf"], g["htf"]) for g in pop}) == 3              # all three pairs get explored
    for g in pop:
        assert tf_hierarchy_ok(g["ltf"], g["mtf"], g["htf"])
        assert g["symbol"] in tfs.pair_symbols(g["mtf"], g["htf"])
    kids = [mutate(g, rng, 1.0, FW, symbols=syms, tfs=tfs) for g in pop]
    assert all(valid_genome(k, syms, tfs) for k in kids)
    crossed = [crossover(pop[i], pop[(i + 7) % 1000], rng) for i in range(1000)]
    assert all(valid_genome(c, syms, tfs) for c in crossed)


def test_crossover_pair_and_symbol_come_from_one_parent():
    syms = ["EURUSD", "GBPUSD"]
    tfs = TFSpace("M15", POOL, _full_avail())
    rng = np.random.default_rng(4)
    a, b = _tf_genome(rng, tfs, syms), _tf_genome(rng, tfs, syms)
    for s in range(300):
        c = crossover(a, b, np.random.default_rng(s))
        triple = (c["mtf"], c["htf"], c["symbol"])
        assert triple in {(a["mtf"], a["htf"], a["symbol"]), (b["mtf"], b["htf"], b["symbol"])}


# ---- no lookahead ---------------------------------------------------------------------------------

def _htf_frame(n=12, start="2021-01-01 00:00"):
    idx = pd.date_range(start, periods=n, freq="h")
    rng = np.random.default_rng(5)
    close = 1.1 + np.cumsum(rng.normal(0, 0.001, n))
    return pd.DataFrame({"open": close, "high": close + 0.001, "low": close - 0.001, "close": close}, index=idx)


def test_aligned_value_uses_only_bars_closed_by_the_ltf_open():
    htf = _htf_frame()
    ltf_idx = pd.date_range("2021-01-01 00:00", periods=40, freq="15min")
    aligned = AlignedInd(df_mod.Ind(htf), align_pos(ltf_idx, htf.index, 3600))
    got = aligned.c
    for i, t in enumerate(ltf_idx):
        done = np.where(htf.index + pd.Timedelta("1h") <= t)[0]        # bars whose close is at or before t
        want = htf["close"].to_numpy()[done[-1]] if len(done) else np.nan
        assert (np.isnan(want) and np.isnan(got[i])) or got[i] == want, (t, got[i], want)


def test_changing_future_higher_bars_never_changes_past_values():
    htf = _htf_frame(n=20)
    ltf_idx = pd.date_range("2021-01-01 00:00", periods=60, freq="15min")
    cut = pd.Timestamp("2021-01-01 04:00")                           # perturb bars that close after this
    before = AlignedInd(df_mod.Ind(htf), align_pos(ltf_idx, htf.index, 3600)).c.copy()
    future = htf.index + pd.Timedelta("1h") > cut
    changed = htf.copy()
    changed.loc[future, ["open", "high", "low", "close"]] += 50.0
    after = AlignedInd(df_mod.Ind(changed), align_pos(ltf_idx, changed.index, 3600)).c
    past = ltf_idx <= cut                                            # LTF bars opened by the cut
    assert np.array_equal(before[past], after[past], equal_nan=True)


# ---- engine: sealed isolation, filters, gates --------------------------------------------------------

def _tfdata(sym, tf, n, seed):
    raw = df_mod.synth(n, seed)
    raw.index = pd.date_range("2021-01-01", periods=n, freq=pd.Timedelta(seconds=df_mod.tf_seconds(tf)))
    cut = int(n * 0.9)
    return Data(sym, tf, raw.iloc[:cut], cost=0.0001, note="t", window="t", seal_at=raw.index[cut])


@pytest.fixture
def market():
    datas = []
    for i, s in enumerate(["EURUSD", "GBPUSD"]):
        datas += [_tfdata(s, "M15", 12000, 1 + i), _tfdata(s, "H1", 3000, 1 + i), _tfdata(s, "H4", 750, 1 + i)]
    return datas


@pytest.fixture
def args():
    return SimpleNamespace(risk=1.0, min_train_trades=10, min_val_trades=5, min_test_trades=5, min_pf=0.0,
                           min_beat_random=0.0, min_nudge=0.0, max_dd=100.0, pop=60, gens=1, finalists=8,
                           seed=1, pin=None, max_per_family=3, top=5, min_train=10)


def test_engine_builds_higher_views_only_from_bars_closed_by_the_shared_seal(market, args):
    eng = Engine(market, args, ltf="M15", pool=["M15", "H1", "H4"])
    assert eng.tfs.pairs == [("H4", "H1")]
    t_end = shared_window(market)[1]
    for sym, v in eng.views.items():
        for tf, (ind, pos) in v.higher.items():
            src = next(d for d in market if d.symbol == sym and d.tf == tf)
            closed = src.df[src.df.index + pd.Timedelta(seconds=df_mod.tf_seconds(tf)) <= t_end]
            assert ind.h.size == len(closed)                       # nothing after the seal is in the arrays
            assert (pos < len(closed)).all()                       # no LTF bar points past the usable bars
        ltf_src = next(d for d in market if d.symbol == sym and d.tf == "M15")
        assert v.ind.h.size == int((ltf_src.df.index < t_end).sum())   # LTF arrays stop at the shared seal


def test_timeframe_filters_only_remove_signals_of_the_ltf_genome(market, args):
    eng = Engine(market, args, ltf="M15", pool=["M15", "H1", "H4"])
    rng = np.random.default_rng(6)
    g = _tf_genome(rng, eng.tfs, eng.symbols)
    g.update(mflt="none", mfp={}, hflt="none", hfp={})
    base, _ = eng.sig_fill(g)
    g2 = dict(g, mflt="trend_ema", mfp={"n": 50}, hflt="adx_min", hfp={"n": 14, "thr": 20})
    filt, _ = eng.sig_fill(g2)
    assert np.all((filt != 0) <= (base != 0))                       # filters never add signals
    assert (filt != 0).sum() < (base != 0).sum() or (base != 0).sum() == 0


def test_random_baseline_mask_uses_the_candidates_timeframe_filters(market, args):
    eng = Engine(market, args, ltf="M15", pool=["M15", "H1", "H4"])
    g = _tf_genome(np.random.default_rng(7), eng.tfs, eng.symbols)
    g.update(mflt="trend_ema", mfp={"n": 50}, hflt="none", hfp={})
    ones = np.ones(eng.view(g).ind.h.size, np.int8)
    masked = eng.tf_mask(g, ones)
    assert masked.sum() < ones.sum()


def test_nudge_and_hill_climb_lock_symbol_timeframes_and_filter_names(market, args):
    eng = Engine(market, args, ltf="M15", pool=["M15", "H1", "H4"])
    rng = np.random.default_rng(8)
    g = _tf_genome(rng, eng.tfs, eng.symbols)
    # Tests the nudge mechanism, not the lean list: pin a filter with numeric params so mfp can move.
    # (The lean space draws only "none" for new genomes.)
    g.update(mflt="vol_high", mfp={"n": 20, "ratio": 1.0})
    locked = ("symbol", "ltf", "mtf", "htf", "mflt", "hflt")
    moved = 0
    for _ in range(200):
        n = nudge(g, rng)
        assert all(n[k] == g[k] for k in locked)
        moved += n["mfp"] != g["mfp"] or n["hfp"] != g["hfp"]
    assert moved > 0                                                 # numeric mfp and hfp do move

    class _Fake:
        def fitness(self, _g):
            return float(rng.random())
    best = local_opt(_Fake(), g, rounds=2)
    assert all(best[k] == g[k] for k in locked)


def test_live_accepts_multi_timeframe_genomes_with_a_valid_hierarchy(market, args):
    # Live runs higher-timeframe filters now (tests/test_discovered_mtf_live.py covers the parity and fail-closed
    # behaviour). The hierarchy and the filter roles are still checked: the entry must sit below htf.
    eng = Engine(market, args, ltf="M15", pool=["M15", "H1", "H4"])
    g = _tf_genome(np.random.default_rng(9), eng.tfs, eng.symbols)
    assert live_compatible(g, ltf="M15") == (True, "ok")
    ok, why = live_compatible(g, ltf="H4")
    assert not ok and "htf must be higher" in why


# ---- end to end through the real entry point ------------------------------------------------------------

def test_end_to_end_three_timeframes_with_a_missing_file(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(df_mod, "DISCOVERY_BREEDING_ENABLED", True)   # this test runs the breeding pipeline
    root = tmp_path / "repo"
    (root / "data").mkdir(parents=True)
    (root / "config").mkdir()
    plan = {"EURUSD": {"M15": 16000, "H1": 4000, "H4": 1000}, "GBPUSD": {"M15": 16000, "H1": 4000}}
    for sym, tfs in plan.items():
        for tf, n in tfs.items():
            raw = df_mod.synth(n, 3)
            raw.index = pd.date_range("2021-01-01", periods=n, freq=pd.Timedelta(seconds=df_mod.tf_seconds(tf)))
            out = raw.reset_index().rename(columns={"index": "time"})
            out["time"] = out["time"].dt.strftime("%Y-%m-%d %H:%M:%S")
            out.to_csv(root / "data" / f"{sym}_{tf}.csv", index=False)
    final = main(["--root", str(root), "--symbols", "EURUSD,GBPUSD", "--timeframes", "M15,H1,H4",
                  "--pop", "120", "--gens", "2", "--finalists", "20", "--min-train-trades", "10",
                  "--min-val-trades", "5", "--min-test-trades", "5", "--min-pf", "0",
                  "--min-beat-random", "0", "--min-nudge", "0", "--max-dd", "100"])
    out = capsys.readouterr().out
    assert "dropped symbols ['GBPUSD']" in out                       # decision C, printed
    assert "H1: skipped - needs two timeframes above it" in out      # H1 has only H4 above it
    assert "EURUSD+GBPUSD|M15" in out or "EURUSD|M15" in out
    # Synthetic data rarely passes every gate, so the candidate list may be empty. The bred genomes are checked
    # through the gene bank instead, which stores them whether or not any candidate survived.
    bank = json.loads((root / "state" / "discovery_gene_bank.json").read_text())
    key = "EURUSD+GBPUSD|M15"
    elites = bank["elite"][key]
    assert elites, "the run must bank genomes for the market"
    for g in elites:
        assert g["ltf"] == "M15" and g["mtf"] == "H4" and g["htf"] == "H1"
        assert g["symbol"] == "EURUSD"                              # GBPUSD cannot take the H4/H1 pair
        assert g["mflt"] in df_mod.TF_ROLE_FILTERS["m"] and g["hflt"] in df_mod.TF_ROLE_FILTERS["h"]
    for c in final:                                                 # any candidate that did survive
        assert c["genome"]["mtf"] == "H4" and c["genome"]["symbol"] == "EURUSD" and c["tf"] == "M15"
    rep = json.loads((root / "reports" / "discovery.json").read_text())
    assert len(rep["candidates"]) == len(final)
