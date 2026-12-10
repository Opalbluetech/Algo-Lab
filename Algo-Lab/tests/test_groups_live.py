"""Groups across cycles (live/groups.py): state round trip, sync after flatten, broker-side close, exit close."""
import asyncio

import numpy as np
import pandas as pd

from algolab.framework.protect import Protection
from algolab.framework.strategies.ladder.group import PositionGroup
from algolab.live import groups as G


def bars(low=1.0960, high=1.1000, close=1.0990, n=40):
    idx = pd.date_range("2026-01-05 00:00", periods=n, freq="5min")
    df = pd.DataFrame({"open": 1.0990, "high": 1.1000, "low": 1.0980, "close": 1.0990}, index=idx)
    df.iloc[-2] = [1.0990, high, low, close]
    df.iloc[-1] = [close, close, close, close]             # forming
    return df


class FakeAd:
    def __init__(self, live_tickets, fail_close=(), df=None, fill_price=None, exit_prices=None):
        self.live = set(live_tickets)
        self.fail_close = set(fail_close)
        self.closed = []
        self.df = df if df is not None else bars()
        self.fill_price = fill_price                 # what close_position reports as the fill (None: not reported)
        self.exit_prices = exit_prices or {}         # ticket -> exit price in the broker's deal history

    def positions_by_magic(self, magic):
        return [{"ticket": t, "side": 1} for t in self.live]

    async def candles(self, name, tf, count):
        return self.df

    def close_position(self, ticket, symbol, side, volume, magic, deviation):
        if ticket in self.fail_close:
            raise RuntimeError("refused")
        self.closed.append(ticket)
        self.live.discard(ticket)
        return {"ticket": ticket} if self.fill_price is None else {"ticket": ticket, "fill_price": self.fill_price}

    def closed_price(self, ticket):
        return self.exit_prices.get(ticket)

    def realized_pnl(self, ticket):
        return 12.5


def group_with(tickets, gid="seq_ocl|EURUSD|2026-01-05 00:00"):
    g = PositionGroup(group_id=gid, symbol="EURUSD", htf_low=1.0950,
                      protection=Protection(atr_trail_enabled=True), target_rr=2.0, ltf="M5")
    for t in tickets:
        g.add_fill(ticket=t, lots=0.10, price=1.1000)
    return g


def tracked_for(tickets):
    return {str(t): {"ticket": t, "strategy": "seq_ocl", "symbol": "EURUSD", "volume": 0.10,
                     "group_id": "g"} for t in tickets}


def test_state_round_trip_keeps_open_groups_only():
    store = {}
    g = group_with([1, 2])
    done = group_with([3], gid="seq_ocl|EURUSD|2026-01-06 00:00")
    done.closed = True
    G.save(lambda k, v: store.__setitem__(k, v), {g.group_id: g, done.group_id: done})
    back = G.load(lambda k, d: store.get(k, d))
    assert list(back) == [g.group_id] and back[g.group_id].open_lots == g.open_lots


def test_sync_drops_children_flatten_already_closed_and_empty_groups():
    g = group_with([1, 2])
    groups = {g.group_id: g}
    G.sync(groups, tracked_for([2]))                     # ticket 1 was flattened and removed from tracked
    assert [c.ticket for c in groups[g.group_id].children] == [2]
    G.sync(groups, {})
    assert groups == {}


def test_manage_closes_a_group_on_stop_out_and_records_each_child():
    g = group_with([1, 2])
    groups = {g.group_id: g}
    tracked = tracked_for([1, 2])
    ad = FakeAd(live_tickets=[1, 2], df=bars(low=1.0940, high=1.0960, close=1.0949))   # close below HTF L
    events = asyncio.run(G.manage(ad, groups, tracked, magic=7, deviation=20))
    assert sorted(ad.closed) == [1, 2]
    assert sorted(e["ticket"] for e in events) == [1, 2] and all(e["reason"] == "SL" for e in events)
    assert tracked == {} and groups == {}


def test_failed_close_keeps_the_group_and_the_unclosed_child():
    g = group_with([1, 2])
    groups = {g.group_id: g}
    tracked = tracked_for([1, 2])
    ad = FakeAd(live_tickets=[1, 2], fail_close=[2], df=bars(low=1.0940, high=1.0960, close=1.0949))
    asyncio.run(G.manage(ad, groups, tracked, magic=7, deviation=20))
    assert g.closed is False and [c.ticket for c in g.children] == [2]
    assert "2" in tracked and "1" not in tracked


def test_a_child_the_broker_already_closed_is_recorded_as_broker_close():
    g = group_with([1, 2])
    groups = {g.group_id: g}
    tracked = tracked_for([1, 2])
    ad = FakeAd(live_tickets=[2], df=bars())                 # ticket 1 gone at the broker, no exit this bar
    events = asyncio.run(G.manage(ad, groups, tracked, magic=7, deviation=20))
    assert [(e["ticket"], e["reason"], e["pnl"]) for e in events] == [(1, "BROKER_CLOSE", 12.5)]
    assert [c.ticket for c in g.children] == [2] and "1" not in tracked


def test_no_exit_on_a_quiet_bar():
    g = group_with([1])
    groups = {g.group_id: g}
    tracked = tracked_for([1])
    ad = FakeAd(live_tickets=[1], df=bars())
    assert asyncio.run(G.manage(ad, groups, tracked, magic=7, deviation=20)) == []
    assert ad.closed == [] and g.closed is False


def test_a_group_exit_records_the_broker_fill_not_the_bar_close():
    # The bar closed at 1.0949 but the stop fill was 1.0944: the event records the fill (audit A10).
    g = group_with([1, 2])
    groups = {g.group_id: g}
    tracked = tracked_for([1, 2])
    ad = FakeAd(live_tickets=[1, 2], df=bars(low=1.0940, high=1.0960, close=1.0949), fill_price=1.0944)
    events = asyncio.run(G.manage(ad, groups, tracked, magic=7, deviation=20))
    assert sorted(e["price"] for e in events) == [1.0944, 1.0944]
    assert {e["price_source"] for e in events} == {"fill"}


def test_a_broker_close_records_the_exit_price_not_the_entry_price():
    g = group_with([1, 2])                                    # entry price 1.1000 for both children
    groups = {g.group_id: g}
    tracked = tracked_for([1, 2])
    ad = FakeAd(live_tickets=[2], df=bars(), exit_prices={1: 1.1010})
    events = asyncio.run(G.manage(ad, groups, tracked, magic=7, deviation=20))
    assert [(e["ticket"], e["reason"], e["price"], e["price_source"]) for e in events] == \
        [(1, "BROKER_CLOSE", 1.1010, "deal")]


def test_a_broker_close_without_a_known_exit_price_says_it_used_the_bar_close():
    g = group_with([1, 2])
    groups = {g.group_id: g}
    tracked = tracked_for([1, 2])
    ad = FakeAd(live_tickets=[2], df=bars(close=1.0990))      # no deal price: the bar close is the stand-in
    events = asyncio.run(G.manage(ad, groups, tracked, magic=7, deviation=20))
    assert [(e["reason"], e["price"], e["price_source"]) for e in events] == [("BROKER_CLOSE", 1.0990, "bar_close")]
