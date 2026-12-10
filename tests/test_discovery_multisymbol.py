from algolab import discovery_factory as DF_BREED
"""Phase 2 acceptance: multi-symbol data and routing (docs/DISCOVERY_SYMBOL_GENE_PLAN.md, Phase 2).

Synthetic data only: real CSV history is not in the repo.
"""
import json
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from algolab import discovery_factory as df_mod
from algolab.discovery_factory import Data, Engine, _aligned_seg, _legacy_seg, run_bt, shared_window


def _data(sym, start, n=4000, seed=1, tf="H1"):
    raw = df_mod.synth(n, seed)
    raw.index = pd.date_range(start, periods=n, freq="h")
    cut = int(n * 0.9)
    return Data(sym, tf, raw.iloc[:cut], cost=0.0001, note="test", window="t", seal_at=raw.index[cut])


@pytest.fixture
def market():
    # EURUSD starts earlier than GBPUSD, so the shared window must start at GBPUSD's first bar.
    return [_data("EURUSD", "2021-01-01", seed=1), _data("GBPUSD", "2021-02-01", seed=2)]


@pytest.fixture
def args():
    return SimpleNamespace(risk=1.0, pop=60, gens=2, finalists=12, min_train_trades=10, min_val_trades=5,
                           min_test_trades=5, min_pf=0.0, min_beat_random=0.0, min_nudge=0.0, max_dd=100.0,
                           seed=1, pin=None, max_per_family=3, top=5)


def _genome(sym=None, fam="ema_cross"):
    rng = np.random.default_rng(3)
    g = df_mod.random_genome(rng, np.ones(len(df_mod.FAM_NAMES)) / len(df_mod.FAM_NAMES))
    g.update(fam=fam, p=df_mod.rand_params(df_mod.FAMILIES[fam]["space"], rng), flt="none", fp={},
             sl=1.5, tp=3.0, dir=0)
    if sym is not None:
        g["symbol"] = sym
    return g


def test_shared_window_ends_at_earliest_seal_and_starts_at_latest_start(market):
    t0, t1 = shared_window(market)
    assert t1 == min(d.seal_at for d in market)
    assert t0 == max(d.df.index[0] for d in market)


def test_no_bar_at_or_after_the_shared_seal_is_used(market, args):
    eng = Engine(market, args)
    t1 = shared_window(market)[1]
    for v in eng.views.values():
        n_shared = int((v.data.df.index < t1).sum())
        assert v.ind.h.size == n_shared                  # indicators are built only up to the shared seal
        assert v.seg["all"][1] == n_shared
        assert v.data.df.index[n_shared - 1] < t1        # last bar used is strictly before the seal


def test_splits_cover_the_same_dates_for_every_symbol(market, args):
    eng = Engine(market, args)
    idx = {s: eng.views[s].data.df.index for s in eng.symbols}
    for key in ("train", "val", "test"):
        starts = []
        for s in eng.symbols:
            a_, _ = eng.views[s].seg[key]
            starts.append(idx[s][a_] if a_ < len(idx[s]) else None)
        assert starts[0] == starts[1], key                 # same first date in every symbol


def test_routing_uses_the_genome_symbol_arrays_and_cost(market, args):
    eng = Engine(market, args)
    for sym in eng.symbols:
        g = _genome(sym)
        v = eng.views[sym]
        sig, fill = eng.sig_fill(g)
        a_, b_ = v.seg["train"]
        expect, _ = run_bt(v.ind.o[a_:b_], v.ind.h[a_:b_], v.ind.l[a_:b_], v.ind.c[a_:b_], v.atr[a_:b_],
                           sig[a_:b_], np.full(len(sig), np.nan)[a_:b_], 1.5, 3.0, int(g["hold"]), v.cost)
        assert np.array_equal(eng.trades(g, "train"), expect)


def test_other_symbol_gives_different_trades(market, args):
    eng = Engine(market, args)
    a = eng.trades(_genome("EURUSD"), "all")
    b = eng.trades(_genome("GBPUSD"), "all")
    assert len(a) != len(b) or not np.array_equal(a, b)


def test_unknown_or_missing_symbol_fails_closed(market, args):
    eng = Engine(market, args)
    with pytest.raises(ValueError):
        eng.trades(_genome("NOPE"), "train")
    with pytest.raises(ValueError):
        eng.trades(_genome(None), "train")


def test_single_symbol_keeps_the_legacy_split_and_needs_no_symbol(args):
    d = _data("EURUSD", "2021-01-01", seed=1)
    eng = Engine(d, args)
    n = len(d.df)
    assert eng.seg == _legacy_seg(n)
    assert eng.symbols == ["EURUSD"] and eng.data.key == "EURUSD|H1"
    eng.trades(_genome(None), "train")                    # genome without symbol still works


def test_legacy_split_arithmetic_is_unchanged():
    assert _legacy_seg(1000) == dict(train=(0, 600), val=(600, 800), test=(800, 1000),
                                     dev=(0, 800), all=(0, 1000))


def test_aligned_seg_is_time_based():
    idx = pd.date_range("2021-01-01", periods=1000, freq="h")
    # window = whole index, end is one hour past the last bar: splits must match the 60/20/20 index split
    seg = _aligned_seg(idx, idx[0], idx[-1] + pd.Timedelta("1h"))
    assert seg == dict(train=(0, 600), val=(600, 800), test=(800, 1000), dev=(0, 800), all=(0, 1000))
    # window starting at bar 100: every split starts at the same time as a shifted window would
    seg2 = _aligned_seg(idx, idx[100], idx[-1] + pd.Timedelta("1h"))
    assert seg2["train"][0] == 100 and seg2["test"][1] == 1000


def test_market_refuses_mixed_timeframes_and_duplicate_symbols(args):
    with pytest.raises(ValueError):
        Engine([_data("EURUSD", "2021-01-01", tf="H1"), _data("GBPUSD", "2021-01-01", tf="M15")], args)
    with pytest.raises(ValueError):
        Engine([_data("EURUSD", "2021-01-01"), _data("EURUSD", "2021-01-01", seed=5)], args)


def test_market_refuses_when_no_shared_window(args):
    a = _data("EURUSD", "2021-01-01", n=2000)
    b = _data("GBPUSD", "2030-01-01", n=2000)           # starts after EURUSD's seal
    with pytest.raises(ValueError):
        Engine([a, b], args)


def test_breed_wires_the_symbol_gene_across_the_market(market, args, monkeypatch):
    monkeypatch.setattr(DF_BREED, "DISCOVERY_BREEDING_ENABLED", True)   # these tests run breed()
    from algolab.discovery_factory import breed, run_gates
    eng = Engine(market, args)
    rng = np.random.default_rng(args.seed)
    fin = breed(eng, args, rng, {})
    seen_symbols = {json.loads(k)["symbol"] for k in eng.cache}
    assert seen_symbols == {"EURUSD", "GBPUSD"}          # both symbols were actually evaluated
    res, fn = run_gates(eng, fin, args, rng)
    assert all(r["symbol"] in eng.symbols for r in res)
