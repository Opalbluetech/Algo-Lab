from algolab import discovery_factory as DF_BREED
"""Phase 4 acceptance: symbol weights feedback loop (docs/DISCOVERY_SYMBOL_GENE_PLAN.md, Phase 4).

Synthetic data only.
"""
import json
from types import SimpleNamespace

import numpy as np
import pytest

from algolab import discovery_factory as df_mod
from algolab.discovery_factory import (SYM_FLOOR, Engine, breed, gate_feedback, seed_pool, store_symbol_weights,
                                       symbol_prior, update_symbol_weights, _floored, _share)

from test_discovery_multisymbol import _data, _genome  # shared synthetic helpers

SYMS = ["EURUSD", "GBPUSD"]


@pytest.fixture
def market():
    return [_data("EURUSD", "2021-01-01", seed=1), _data("GBPUSD", "2021-02-01", seed=2)]


@pytest.fixture
def args():
    return SimpleNamespace(risk=1.0, pop=60, gens=1, finalists=12, min_train_trades=10, min_val_trades=5,
                           min_test_trades=5, min_pf=0.0, min_beat_random=0.0, min_nudge=0.0, max_dd=100.0,
                           seed=1, pin=None, max_per_family=3, top=5)


def test_floor_and_sum_hold_after_many_one_sided_updates():
    sw = np.full(3, 1 / 3)
    for _ in range(500):
        sw = update_symbol_weights(sw, np.array([1.0, 0.0, 0.0]))
    assert abs(sw.sum() - 1.0) < 1e-12
    assert (sw >= SYM_FLOOR - 1e-12).all()
    # fixed point of w = floor + (1 - 3*floor) * (0.8*w + 0.2*[1,0,0]): leader 0.6875, each loser 0.15625
    assert sw[0] == pytest.approx(0.6875, abs=1e-6)
    assert sw[1] == pytest.approx(0.15625, abs=1e-6) and sw[2] == pytest.approx(0.15625, abs=1e-6)


def test_no_shares_leaves_weights_unchanged():
    sw = np.array([0.7, 0.3])
    assert update_symbol_weights(sw, None) is sw


def test_floored_never_drops_below_the_floor_for_any_input():
    rng = np.random.default_rng(5)
    for _ in range(200):
        w = _floored(rng.random(4) * rng.integers(0, 2, 4))
        assert abs(w.sum() - 1.0) < 1e-12 and (w >= SYM_FLOOR - 1e-12).all()


def test_old_or_bad_bank_gives_uniform_or_safe_weights():
    assert np.allclose(symbol_prior({}, SYMS), [0.5, 0.5])                           # no symbol_weights yet
    assert np.allclose(symbol_prior({"symbol_weights": {"EURUSD": "bad", "GBPUSD": -3}}, SYMS), [0.5, 0.5])
    w = symbol_prior({"symbol_weights": {"EURUSD": 0.9}}, SYMS)                     # unknown symbol takes the mean
    assert np.allclose(w, [0.5, 0.5])
    assert abs(w.sum() - 1.0) < 1e-12


def test_share_is_none_for_no_genomes_and_counts_otherwise():
    assert _share([], SYMS) is None
    assert np.allclose(_share(["EURUSD", "EURUSD", "GBPUSD"], SYMS), [2 / 3, 1 / 3])


def test_legacy_sym_tf_elites_are_migrated_and_the_bank_is_not_changed(market):
    legacy = _genome(None)                                    # old genome: no symbol key
    bank = {"weights": {}, "elite": {"EURUSD|H1": [legacy]}}
    before = json.dumps(bank, sort_keys=True)
    eng = Engine(market, SimpleNamespace(risk=1.0, min_train_trades=10))
    pool = seed_pool(bank, eng)
    assert len(pool) == 1 and pool[0]["symbol"] == "EURUSD"
    assert json.dumps(bank, sort_keys=True) == before        # bank untouched


def test_single_symbol_keeps_its_own_elites_without_injection(market):
    legacy = _genome(None)
    one = Engine(market[0], SimpleNamespace(risk=1.0, min_train_trades=10))
    bank = {"elite": {one.data.key: [legacy]}}
    pool = seed_pool(bank, one)
    assert pool == [legacy] and "symbol" not in pool[0]


def test_gate_feedback_uses_nudge_survivors_and_ignores_holdout(market, args):
    eng = Engine(market, args)
    bank = {}
    eng.reached_holdout = {"EURUSD"}                 # hold-out results must not move the weights
    eng.nudge_passed = []
    gate_feedback(bank, eng)
    assert "symbol_weights" not in bank              # nothing passed the nudge gate: no change

    eng.nudge_passed = ["GBPUSD"] * 10
    gate_feedback(bank, eng)
    w = bank["symbol_weights"]
    assert w["GBPUSD"] > w["EURUSD"]
    assert abs(sum(w.values()) - 1.0) < 1e-12 and min(w.values()) >= SYM_FLOOR - 1e-12


def test_breed_stores_floored_weights_and_the_prior_steers_the_population(market, args, monkeypatch):
    monkeypatch.setattr(DF_BREED, "DISCOVERY_BREEDING_ENABLED", True)   # these tests run breed()
    eng = Engine(market, args)
    bank = {"symbol_weights": {"EURUSD": 0.9, "GBPUSD": 0.1}}
    breed(eng, args, np.random.default_rng(args.seed), bank)
    w = bank["symbol_weights"]
    assert set(w) == set(SYMS)
    assert abs(sum(w.values()) - 1.0) < 1e-12 and min(w.values()) >= SYM_FLOOR - 1e-12
    counts = {s: 0 for s in SYMS}
    for k in eng.cache:
        counts[json.loads(k)["symbol"]] += 1
    assert counts["EURUSD"] > counts["GBPUSD"]              # the heavier prior breeds more EURUSD genomes


def test_store_writes_only_the_market_symbols(market):
    bank = {"symbol_weights": {"XAUUSD": 0.4}}
    store_symbol_weights(bank, SYMS, np.array([0.6, 0.4]))
    assert bank["symbol_weights"] == {"XAUUSD": 0.4, "EURUSD": 0.6, "GBPUSD": 0.4}
