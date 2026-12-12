"""Gate-funnel counters (seq/funnel.py and the counted ladder path). Counting must be exact and must never change an
order: the counts are checked against what newest_orders really returns, seed by seed."""
import pandas as pd

from algolab.framework.strategies.ladder.book import LotSpec
from algolab.framework.strategies.seq import funnel as F
from algolab.framework.strategies.seq import ladder_feed as LF
from test_seq_cycle import frames

SPEC = LotSpec(contract_size=100_000, lot_step=0.01, min_lot=0.01, max_lots=50.0, rate=1.0)


def atr_for(ltf, value=0.0020):
    return {t: value for t in ltf.index}


def test_counts_outside_a_collector_are_dropped():
    F.hit("bars_evaluated")
    F.block("no_ladder")
    with F.collect() as f:
        assert f.as_dict()["gates"]["bars_evaluated"] == 0


def test_collect_counts_and_nests():
    with F.collect() as outer:
        F.hit("bars_evaluated", 2)
        with F.collect() as inner:
            F.hit("bars_evaluated")
            F.block("no_ltf_trigger")
        F.block("no_equity")
    assert outer.as_dict() == {"gates": {**{g: 0 for g in F.GATES}, "bars_evaluated": 2},
                               "blocks": {"no_equity": 1}}
    assert inner.as_dict()["gates"]["bars_evaluated"] == 1
    assert inner.as_dict()["blocks"] == {"no_ltf_trigger": 1}


def test_flat_data_is_blocked_at_the_htf_sweep():
    flat = pd.DataFrame({"open": 1.1, "high": 1.1, "low": 1.1, "close": 1.1},
                        index=pd.date_range("2026-01-01", periods=50, freq="15min"))
    with F.collect() as f:
        assert LF.newest_orders("egpattern_open", flat, flat, flat, equity=10_000, spec=SPEC,
                                allocation_pct=2.5, buffer_room=0.01, atr_by_time={}) == []
    d = f.as_dict()
    assert d["gates"]["htf_sweep_ok"] == 0 and d["gates"]["orders_emitted"] == 0
    assert d["blocks"] == {"no_htf_sweep": 1}


def test_every_bar_is_counted_once_and_totals_are_exact():
    # Fixture seeds 0-59 for egpattern_open: 19 bars have no HTF sweep, 41 have a sweep but no newest-bar trigger.
    # No seed gives an order here, so the order path is covered by the counts staying at zero.
    totals = {"htf_sweep_ok": 0, "ltf_trigger_ok": 0, "risk_rr_ok": 0, "no_htf_sweep": 0, "no_ltf_trigger": 0}
    for seed in range(60):
        m, h, l = frames(seed)
        with F.collect() as f:
            out = LF.newest_orders("egpattern_open", m, h, l, equity=10_000, spec=SPEC, allocation_pct=2.5,
                                   buffer_room=0.01, atr_by_time=atr_for(l))
        d = f.as_dict()
        assert out == []
        for g in ("htf_sweep_ok", "ltf_trigger_ok", "risk_rr_ok"):
            totals[g] += d["gates"][g]
        for r in ("no_htf_sweep", "no_ltf_trigger"):
            totals[r] += d["blocks"].get(r, 0)
        # a bar either passes the HTF sweep or is blocked there, never both
        assert (d["gates"]["htf_sweep_ok"] == 1) != ("no_htf_sweep" in d["blocks"])
    assert totals == {"htf_sweep_ok": 41, "ltf_trigger_ok": 0, "risk_rr_ok": 0,
                      "no_htf_sweep": 19, "no_ltf_trigger": 41}


def test_zero_equity_is_blocked_after_the_htf_sweep():
    m, h, l = frames(0)
    with F.collect() as f:
        assert LF.newest_orders("egpattern_open", m, h, l, equity=0, spec=SPEC, allocation_pct=2.5,
                                buffer_room=0.01, atr_by_time=atr_for(l)) == []
    d = f.as_dict()
    if d["gates"]["htf_sweep_ok"]:
        assert d["blocks"] == {"no_equity": 1}
    else:
        assert d["blocks"] == {"no_htf_sweep": 1}
