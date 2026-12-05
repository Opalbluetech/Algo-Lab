"""Audit H1: DRY_RUN=true means nothing reaches the broker, exits included. A would-be exit is logged and
alerted, and the position stays tracked and is re-evaluated next cycle."""
import asyncio

import pandas as pd
import pytest

from algolab.framework.protect import Protection
from algolab.framework.strategies.ladder.group import PositionGroup
from algolab.live import groups as groupstore
from algolab.live import positions as P
from algolab.ops import alerts

MAGIC = 20262002


@pytest.fixture(autouse=True)
def no_alerts(monkeypatch):
    sent = []
    monkeypatch.setattr(alerts, "send", lambda text, level="INFO", **kw: sent.append((level, text)))
    return sent


class Ad:
    def __init__(self, live, bars):
        self.live = dict(live)            # ticket -> open position
        self.bars = bars
        self.closed = []

    def positions_by_magic(self, magic):
        return [dict(p, ticket=t) for t, p in self.live.items()]

    def position_tickets(self, magic):
        return set(self.live)

    async def candles(self, symbol, tf, count):
        return self.bars

    def close_position(self, ticket, symbol, side, volume, magic, deviation):
        self.closed.append(ticket)
        self.live.pop(ticket)
        return {"fill_price": 1.1}

    def realized_pnl(self, ticket):
        return None


def bars_5m(n=6, low=1.0990, high=1.1010, close=1.1):
    idx = pd.date_range("2026-01-01", periods=n, freq="5min")
    return pd.DataFrame({"open": 1.1, "high": high, "low": low, "close": close}, index=idx)


def plain_record(ticket=7, bars=None):
    closed = bars.iloc[:-1]
    return {"ticket": ticket, "strategy": "scalp", "symbol": "EURUSD", "side": "BUY", "kind": "plain",
            "sl": 1.0, "tp": None, "entry": 1.1, "volume": 0.1, "ltf": "M5", "delta_s": 300,
            "last_bar": str(closed.index[0]), "exit_after": str(closed.index[-2])}


def live_position(volume=0.1):
    return {"symbol": "EURUSD", "side": 1, "volume": volume, "price_open": 1.1}


def test_dry_run_time_exit_is_reported_not_sent_and_stays_tracked(no_alerts):
    bars = bars_5m()
    ad = Ad({7: live_position()}, bars)
    tracked = {"7": plain_record(7, bars)}
    events = asyncio.run(P.manage(ad, tracked, magic=MAGIC, deviation=20, dry_run=True))
    assert ad.closed == [] and events == []
    assert "7" in tracked
    assert any("would" in text for _, text in no_alerts)


def test_live_time_exit_still_closes(no_alerts):
    bars = bars_5m()
    ad = Ad({7: live_position()}, bars)
    tracked = {"7": plain_record(7, bars)}
    events = asyncio.run(P.manage(ad, tracked, magic=MAGIC, deviation=20))
    assert ad.closed == [7] and [e["reason"] for e in events] == ["TIME"]
    assert "7" not in tracked


def test_dry_run_flatten_closes_nothing_and_keeps_the_record():
    bars = bars_5m()
    ad = Ad({7: live_position()}, bars)
    tracked = {"7": plain_record(7, bars)}
    events = P.flatten(ad, tracked, magic=MAGIC, deviation=20, reason="PROP", dry_run=True)
    assert ad.closed == [] and events == [] and "7" in tracked


def test_dry_run_orphan_flatten_closes_nothing():
    ad = Ad({9: live_position()}, bars_5m())
    events = P.flatten_orphans(ad, {}, magic=MAGIC, deviation=20, reason="PROP", dry_run=True)
    assert ad.closed == [] and events == []
    assert 9 in ad.live


def _group_with_child():
    g = PositionGroup(group_id="seq_ocl|EURUSD|t", symbol="EURUSD", htf_low=1.0950, protection=Protection(),
                      pip=0.0001, ltf="M5")
    g.add_fill(ticket=3, lots=0.1, price=1.1000)
    return g


def test_dry_run_group_exit_is_not_sent_and_the_group_is_unchanged(no_alerts):
    # Closed bars close below the HTF low (1.0950): a stop-out.
    bars = bars_5m(n=40, low=1.0900, high=1.1010, close=1.0900)
    ad = Ad({3: live_position()}, bars)
    groups = {"seq_ocl|EURUSD|t": _group_with_child()}
    tracked = {"3": {"ticket": 3, "strategy": "seq_ocl", "symbol": "EURUSD", "side": "BUY", "volume": 0.1,
                     "group_id": "seq_ocl|EURUSD|t", "entry": 1.1}}
    asyncio.run(groupstore.manage(ad, groups, tracked, magic=MAGIC, deviation=20, dry_run=True))
    assert ad.closed == []
    assert groups["seq_ocl|EURUSD|t"].open_lots == pytest.approx(0.1)
    assert "3" in tracked
    assert any("would" in text for _, text in no_alerts)


def test_live_group_exit_still_closes():
    bars = bars_5m(n=40, low=1.0900, high=1.1010, close=1.0900)
    ad = Ad({3: live_position()}, bars)
    groups = {"seq_ocl|EURUSD|t": _group_with_child()}
    tracked = {"3": {"ticket": 3, "strategy": "seq_ocl", "symbol": "EURUSD", "side": "BUY", "volume": 0.1,
                     "group_id": "seq_ocl|EURUSD|t", "entry": 1.1}}
    asyncio.run(groupstore.manage(ad, groups, tracked, magic=MAGIC, deviation=20))
    assert ad.closed == [3]
