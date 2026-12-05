"""Audit C3: a prop FAILED or weekend flatten closes every broker position with this magic number,
including orphans that nothing tracks. Anything that cannot be closed raises a CRITICAL alert."""
import asyncio
from types import SimpleNamespace

import pytest

from algolab.framework.prop import FAILED
from algolab.live import framework_runner as FR
from algolab.live import positions as P
from algolab.live.adapter import AdapterError
from algolab.ops import alerts, journal
from algolab.ops import state as S

MAGIC = 20262002


class FakeAd:
    def __init__(self, live, fail=()):
        self.live = dict(live)           # ticket -> position dict
        self.fail = set(fail)
        self.closed = []

    def positions_by_magic(self, magic):
        return [dict(p, ticket=t) for t, p in self.live.items()]

    def position_tickets(self, magic):
        return set(self.live)

    def close_position(self, ticket, symbol, side, volume, magic, deviation):
        if ticket in self.fail:
            raise AdapterError(f"close {ticket} refused")
        self.closed.append((ticket, volume))
        self.live.pop(ticket)
        return {"fill_price": 1.1}

    def realized_pnl(self, ticket):
        return None

    def account_currency(self):
        return "USD"


def _pos(symbol="EURUSD", side=1, volume=0.1):
    return {"symbol": symbol, "side": side, "volume": volume}


def test_orphans_are_closed_and_tracked_positions_are_left_alone():
    ad = FakeAd({1: _pos(), 2: _pos(volume=0.2)})
    tracked = {"1": {"ticket": 1, "strategy": "s", "symbol": "EURUSD", "side": "BUY", "volume": 0.1}}
    events = P.flatten_orphans(ad, tracked, magic=MAGIC, deviation=20, reason="PROP")
    assert ad.closed == [(2, 0.2)]
    assert [e["ticket"] for e in events] == [2] and events[0]["reason"] == "PROP"
    assert 1 in ad.live                                   # tracked: flatten() handles it, not this


def test_an_orphan_that_cannot_be_closed_stays_open_and_alerts(monkeypatch):
    sent = []
    monkeypatch.setattr(alerts, "send", lambda text, level="INFO", **kw: sent.append((level, text)))
    ad = FakeAd({5: _pos()}, fail={5})
    events = P.flatten_orphans(ad, {}, magic=MAGIC, deviation=20, reason="PROP")
    assert events == [] and 5 in ad.live
    assert any(level == "CRITICAL" and "5" in text for level, text in sent)


def test_a_prop_failed_flatten_closes_an_orphan_even_with_nothing_tracked(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "STATE_DIR", tmp_path)
    monkeypatch.setattr(alerts, "send", lambda *a, **k: None)
    monkeypatch.setattr(journal, "record_close", lambda ev: None)

    class FailedGuard:
        r = None
        s = SimpleNamespace(profile="test", fail_reason="daily loss")

        def update(self, now, equity):
            return [FAILED]

        def must_flatten(self, now):
            return FAILED

        def summary(self):
            return {}

        def state_dict(self):
            return {}

        def max_lots_for(self, *a):
            return 0.0

        def check_entry(self, *a):
            return False, "prop FAILED"

    monkeypatch.setattr(FR, "guard_from_config", lambda cfg, st: FailedGuard())
    ad = FakeAd({9: _pos()})
    cfg = {"enabled": True, "magic": MAGIC, "deviation_points": 20, "max_open": 3, "timeframe": "M5",
           "strategies": []}
    res = asyncio.run(FR.run_framework(ad, {"dry_run": False}, [], 10_000.0, cfg=cfg,
                                       prop_cfg={"enabled": True}, allow_entries=False))
    assert ad.closed == [(9, 0.1)]
    assert any(e["ticket"] == 9 for e in res["events"])
