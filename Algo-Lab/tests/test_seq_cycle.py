"""Cycle event generator (seq/cycle.py): the ladder's event stream. Structure and invariants on seeded random
data. Full parity with Algo-Pro run_cycles (340 cases, zero mismatches) is in the scratch harness, not here.
The fixtures have a 4-bar HTF, so no HTF OCL forms there: these tests use generated series instead."""
import numpy as np
import pandas as pd
import pytest

from algolab.framework.strategies.ladder import tree as T
from algolab.framework.strategies.seq import cycle as C

KINDS = ["egpattern_open", "egpattern_body", "ocl_key", "ocl_top", "ocl_bottom"]
STATUSES = {"waiting", "open", "htf_invalidated", "mtf_invalidated"}


def make(n, seed, freq, vol=1.0):
    rng = np.random.default_rng(seed)
    close = 1.1 + np.cumsum(rng.normal(0, 0.0008 * vol, n))
    open_ = np.r_[close[0], close[:-1]]
    high = np.maximum(open_, close) + rng.uniform(0, 0.0007 * vol, n)
    low = np.minimum(open_, close) - rng.uniform(0, 0.0007 * vol, n)
    idx = pd.date_range("2026-01-01", periods=n, freq=freq)
    return pd.DataFrame({"open": open_, "high": high, "low": low, "close": close}, index=idx)


def frames(seed):
    return make(400, seed, "15min", vol=2.0), make(160, seed + 1000, "1h", vol=6.0), make(900, seed + 2000, "5min")


def cycles_found():
    out = []
    for seed in range(60):
        m, h, l = frames(seed)
        for kind in KINDS:
            r = C.run(kind, m, h, l)
            if r is not None:
                out.append((seed, kind, r))
    return out


FOUND = cycles_found()


def test_the_generator_finds_cycles_on_the_seeded_data():
    assert len(FOUND) >= 10                      # guards every test below from passing on empty data


def test_no_mtf_touch_means_no_cycles():
    flat = pd.DataFrame({"open": 1.1, "high": 1.1, "low": 1.1, "close": 1.1},
                        index=pd.date_range("2026-01-01", periods=50, freq="15min"))
    assert C.run("egpattern_open", flat, flat, flat) is None


@pytest.mark.parametrize("seed,kind,r", FOUND)
def test_statuses_are_known_and_each_cycle_has_a_low(seed, kind, r):
    for c in r.cycles:
        assert c.status in STATUSES
        assert c.htf_low is not None and c.htf_key_time is not None


@pytest.mark.parametrize("seed,kind,r", FOUND)
def test_ltf_events_come_after_the_htf_key_touch(seed, kind, r):
    for c in r.cycles:
        for ev in c.events:
            assert ev[3] >= c.htf_key_time


@pytest.mark.parametrize("seed,kind,r", FOUND)
def test_events_are_in_time_order_within_a_cycle(seed, kind, r):
    for c in r.cycles:
        times = [ev[3] for ev in c.events]
        assert times == sorted(times)


@pytest.mark.parametrize("seed,kind,r", FOUND)
def test_tree_events_are_sorted_with_higher_levels_first(seed, kind, r):
    keys = [(e[-1], 0 if e[0] in C.HIGHER_LEVEL_EVENTS else 1) for e in r.tree_events]
    assert keys == sorted(keys)


@pytest.mark.parametrize("seed,kind,r", FOUND)
def test_the_tree_plans_every_touch_with_a_decision(seed, kind, r):
    decisions = T.plan(r.tree_events, 2.5)
    touches = [e for e in r.tree_events if e[0] in ("ltf_agg_touch", "ltf_cons_touch")]
    assert len(decisions) == len(r.tree_events)
    assert sum(1 for d in decisions if d.event[0] in ("ltf_agg_touch", "ltf_cons_touch")) == len(touches)


@pytest.mark.parametrize("seed,kind,r", FOUND)
def test_the_tree_never_budgets_more_than_the_allocation(seed, kind, r):
    decisions = T.plan(r.tree_events, 2.5)
    granted = sum(d.fraction for d in decisions if d.refused is None)
    assert granted <= 0.025 + 1e-9
