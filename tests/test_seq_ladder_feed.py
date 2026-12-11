"""Ladder feed (seq/ladder_feed.py): orders on the newest closed LTF bar, replayed from history.
Fail closed: no ATR, no buffer room, no equity or no cycle means no order."""
import numpy as np
import pandas as pd
import pytest

from algolab.framework.strategies.ladder.book import LotSpec
from algolab.framework.strategies.seq import ladder_feed as LF
from algolab.framework.strategies.seq import cycle as C
from test_seq_cycle import KINDS, frames

SPEC = LotSpec(contract_size=100_000, lot_step=0.01, min_lot=0.01, max_lots=50.0, rate=1.0)


def atr_for(ltf, value=0.0020):
    return {t: value for t in ltf.index}


def run_all(kind, buffer_room=0.01, with_atr=True):
    out = []
    for seed in range(60):
        m, h, l = frames(seed)
        out.append(LF.newest_orders(kind, m, h, l, equity=10_000, spec=SPEC, allocation_pct=2.5,
                                    buffer_room=buffer_room, atr_by_time=atr_for(l) if with_atr else None))
    return out


@pytest.mark.parametrize("kind", KINDS)
def test_orders_respect_the_per_order_cap_and_the_lot_rules(kind):
    for orders in run_all(kind):
        for o in orders:
            assert o.lots >= SPEC.min_lot and o.lots <= SPEC.max_lots
            assert o.risk_fraction <= 0.004 + 1e-12
            assert o.stop is not None and o.stop > 0


def test_fail_closed_without_atr():
    assert all(orders == [] for orders in run_all("egpattern_open", with_atr=False))


def test_fail_closed_without_buffer_room():
    assert all(orders == [] for orders in run_all("egpattern_open", buffer_room=None))


def test_flat_data_gives_no_orders():
    flat = pd.DataFrame({"open": 1.1, "high": 1.1, "low": 1.1, "close": 1.1},
                        index=pd.date_range("2026-01-01", periods=50, freq="15min"))
    assert LF.newest_orders("egpattern_open", flat, flat, flat, equity=10_000, spec=SPEC,
                            allocation_pct=2.5, buffer_room=0.01, atr_by_time={}) == []


def test_zero_equity_gives_no_orders():
    m, h, l = frames(0)
    assert LF.newest_orders("ocl_key", m, h, l, equity=0, spec=SPEC, allocation_pct=2.5,
                            buffer_room=0.01, atr_by_time=atr_for(l)) == []


def test_the_replay_is_deterministic():
    m, h, l = frames(3)
    a = LF.newest_orders("ocl_key", m, h, l, equity=10_000, spec=SPEC, allocation_pct=2.5,
                         buffer_room=0.01, atr_by_time=atr_for(l))
    b = LF.newest_orders("ocl_key", m, h, l, equity=10_000, spec=SPEC, allocation_pct=2.5,
                         buffer_room=0.01, atr_by_time=atr_for(l))
    assert [(o.ocl_id, o.lots, o.price) for o in a] == [(o.ocl_id, o.lots, o.price) for o in b]


def test_orders_are_placed_on_real_touches_when_the_account_is_large_enough():
    """Truncate the data at each real touch: the touch is then the newest bar, and the feed must place it."""
    placed = 0
    for seed in range(60):
        m, h, l = frames(seed)
        for kind in KINDS:
            ev = C.run(kind, m, h, l)
            if ev is None:
                continue
            for c in ev.cycles[:1]:
                for name, ocl, price, t in [e for e in c.events if e[0] in ("aggressive", "conservative")][:1]:
                    mm, hh, ll = m.loc[:t], h.loc[:t], l.loc[:t]
                    orders = LF.newest_orders(kind, mm, hh, ll, equity=1_000_000, spec=SPEC, allocation_pct=2.5,
                                              buffer_room=0.01, atr_by_time=atr_for(ll),
                                              target_rr=2.0, trail_enabled=True)
                    for o in orders:
                        assert o.ocl_id == ocl and o.price == pytest.approx(price)
                    placed += len(orders)
    assert placed >= 1          # otherwise the feed is untested on real touches


def test_small_account_with_a_wide_htf_stop_places_nothing():
    """Leaf budgets on 10 000 equity with a ~3.6 % HTF stop are below the 0.01 lot minimum: refused, not rounded up."""
    m, h, l = frames(13)
    ev_kind = "ocl_bottom"
    t_touch = next(e[3] for c in C.run(ev_kind, m, h, l).cycles for e in c.events if e[0] == "aggressive")
    orders = LF.newest_orders(ev_kind, m.loc[:t_touch], h.loc[:t_touch], l.loc[:t_touch], equity=10_000,
                              spec=SPEC, allocation_pct=2.5, buffer_room=0.01, atr_by_time=atr_for(l))
    assert orders == []
