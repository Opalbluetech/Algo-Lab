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

    def pending_orders_by_magic(self, magic):
        return []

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


# --- C3 gap: resting (pending) orders and peg remainders must not survive a prop FAILED or weekend flatten ---
class _PendingAd(FakeAd):
    def __init__(self, live, pending, cancel_fail=()):
        super().__init__(live)
        self.pending = set(pending)            # tickets of resting orders with this magic
        self.cancel_fail = set(cancel_fail)
        self.cancelled = []

    def pending_orders_by_magic(self, magic):
        return [{"ticket": t, "symbol": "EURUSD"} for t in sorted(self.pending)]

    def cancel_order(self, ticket):
        if ticket in self.cancel_fail:
            raise AdapterError(f"cancel {ticket} refused")
        self.pending.discard(ticket)
        self.cancelled.append(ticket)
        return True


class _Guard:
    r = None
    s = SimpleNamespace(profile="test", fail_reason="daily loss")

    def __init__(self, why):
        self.why = why

    def update(self, now, equity):
        return [FAILED] if self.why == FAILED else []

    def must_flatten(self, now):
        return self.why

    def summary(self):
        return {}

    def state_dict(self):
        return {}


def _run_flatten(monkeypatch, tmp_path, ad, why, sent=None):
    from algolab.live import peg
    monkeypatch.setattr(S, "STATE_DIR", tmp_path)
    if sent is None:
        monkeypatch.setattr(alerts, "send", lambda *a, **k: None)
    else:
        monkeypatch.setattr(alerts, "send", lambda text, level="INFO", **kw: sent.append((level, text)))
    monkeypatch.setattr(journal, "record_close", lambda ev: None)
    monkeypatch.setattr(FR, "guard_from_config", lambda cfg, st: _Guard(why))
    peg.save_remainders([{"id": "r1", "symbol": "EURUSD", "side": "BUY", "lots": 0.1, "cycles_left": 2}])
    cfg = {"enabled": True, "magic": MAGIC, "deviation_points": 20, "max_open": 3, "timeframe": "M5",
           "strategies": []}
    asyncio.run(FR.run_framework(ad, {"dry_run": False}, [], 10_000.0, cfg=cfg,
                                 prop_cfg={"enabled": True}, allow_entries=False))
    return peg


def test_a_prop_failed_flatten_cancels_resting_orders(tmp_path, monkeypatch):
    ad = _PendingAd({}, pending={77, 78})
    _run_flatten(monkeypatch, tmp_path, ad, FAILED)
    assert sorted(ad.cancelled) == [77, 78]
    assert ad.pending == set()


def test_a_prop_failed_flatten_clears_peg_remainders(tmp_path, monkeypatch):
    ad = _PendingAd({}, pending=set())
    peg = _run_flatten(monkeypatch, tmp_path, ad, FAILED)
    assert peg.load_remainders() == []


def test_a_weekend_flatten_cancels_resting_orders_but_keeps_remainders(tmp_path, monkeypatch):
    ad = _PendingAd({}, pending={77})
    peg = _run_flatten(monkeypatch, tmp_path, ad, "WEEKEND")
    assert ad.cancelled == [77]
    assert [r["id"] for r in peg.load_remainders()] == ["r1"]


def test_an_order_that_cannot_be_cancelled_stays_resting_and_alerts(tmp_path, monkeypatch):
    sent = []
    ad = _PendingAd({}, pending={77}, cancel_fail={77})
    _run_flatten(monkeypatch, tmp_path, ad, FAILED, sent=sent)
    assert ad.pending == {77}
    assert any(level == "CRITICAL" and "77" in text for level, text in sent)
