"""Phase 3 acceptance: gates stay protected for the symbol gene (docs/DISCOVERY_SYMBOL_GENE_PLAN.md, Phase 3).

Synthetic data only.
"""
from types import SimpleNamespace

import numpy as np
import pytest

from algolab import discovery_factory as df_mod
from algolab.discovery_factory import Engine, holdout_key, holdout_record, holdout_spent, nudge, run_gates

from test_discovery_multisymbol import _data, _genome  # shared synthetic helpers

FW = np.ones(len(df_mod.FAM_NAMES)) / len(df_mod.FAM_NAMES)
SYMS = ["EURUSD", "GBPUSD"]


@pytest.fixture
def market():
    return [_data("EURUSD", "2021-01-01", seed=1), _data("GBPUSD", "2021-02-01", seed=2)]


@pytest.fixture
def args():
    return SimpleNamespace(risk=1.0, pop=60, gens=2, finalists=12, min_train_trades=10, min_val_trades=5,
                           min_test_trades=5, min_pf=0.0, min_beat_random=0.0, min_nudge=0.0, max_dd=100.0,
                           seed=1, pin=None, max_per_family=3, top=5)


def test_nudge_moves_numeric_genes_within_15_percent_and_locks_the_rest():
    r = np.random.default_rng(21)
    g = df_mod.random_genome(r, FW, SYMS)
    moved = 0
    for _ in range(300):
        n = nudge(g, r)
        assert (n["symbol"], n["fam"], n["flt"], n["dir"]) == (g["symbol"], g["fam"], g["flt"], g["dir"])
        assert n["hold"] == g["hold"]                         # fixed cap is never touched
        for k in ("sl", "tp"):
            assert abs(n[k] - g[k]) <= 0.15 * abs(g[k]) + 0.011
        for k, v in g["p"].items():
            if isinstance(v, float):
                assert abs(n["p"][k] - v) <= 0.15 * abs(v) + 0.011
            else:
                assert abs(n["p"][k] - v) <= 0.15 * abs(v) + 1
        moved += n["p"] != g["p"] or n["sl"] != g["sl"]
    assert moved > 0


def test_every_gate_call_scores_the_candidate_on_its_own_symbol(market, args, monkeypatch):
    """Random baseline, Monte Carlo, nudge and hold-out all go through Engine.trades. Each call must use the
    arrays of the candidate's own symbol, so the signal length must match that symbol's view."""
    eng = Engine(market, args)
    rng = np.random.default_rng(args.seed)
    r = np.random.default_rng(31)
    finalists = [(0.0, df_mod.random_genome(r, FW, SYMS)) for _ in range(40)]
    calls = []
    orig = Engine.trades

    def spy(self, g, seg, sig=None, fill=None):
        if sig is not None:
            calls.append((g["symbol"], len(sig)))
            assert len(sig) == len(self.views[g["symbol"]].ind.h)
        return orig(self, g, seg, sig, fill)

    monkeypatch.setattr(Engine, "trades", spy)
    run_gates(eng, finalists, args, rng)
    assert calls, "gates made no scored calls"
    assert {s for s, _ in calls} <= set(SYMS)


def test_holdout_ledger_counts_each_symbol_separately(market, args):
    eng = Engine(market, args)
    led = {}
    eng.reached_holdout = {"EURUSD"}
    holdout_record(led, eng, "2026-12-09T00:00:00+00:00")
    assert led == {holdout_key("EURUSD", "H1", eng.data.window):
                   dict(uses=1, last="2026-12-09T00:00:00+00:00")}
    assert holdout_spent(led, eng, max_uses=1) == ["EURUSD"]
    assert holdout_spent(led, eng, max_uses=2) == []           # GBPUSD never reached its hold-out


def test_single_symbol_ledger_key_matches_the_legacy_format(args):
    from algolab.discovery_factory import Data
    d = _data("EURUSD", "2021-01-01", seed=1)
    eng = Engine(d, args)
    assert holdout_key("EURUSD", "H1", d.window) == f"{d.key}|{d.window}"
    assert holdout_spent({}, eng, max_uses=3) == []
