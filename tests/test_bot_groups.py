"""Bot wiring for position groups (plan 6.6): fills join their group, a group exit closes every child at the
broker, a failed close keeps the group open (fail closed). Uses a fake adapter; nothing reaches MT5."""
import asyncio

import pytest

from algolab.framework.bot import Bot
from algolab.framework.protect import Protection
from algolab.framework.strategies.ladder.group import PositionGroup


class FakeAd:
    def __init__(self, fail_close_for=()):
        self.tickets = iter(range(100, 200))
        self.closed = []
        self.fail_close_for = set(fail_close_for)
        self.opened = []

    async def open_positions(self):
        return 0

    def market_order(self, symbol, side, lots, sl, tp, magic, deviation):
        t = next(self.tickets)
        self.opened.append(t)
        return {"ticket": t, "price": 1.1000 if len(self.opened) == 1 else 1.1010, "volume": lots}

    def close_position(self, ticket, symbol, side, volume, magic, deviation):
        if ticket in self.fail_close_for:
            raise RuntimeError("broker refused the close")
        self.closed.append((ticket, volume))
        return {"ticket": ticket}


def make_bot(ad):
    group = PositionGroup(group_id="cycle-1", symbol="EURUSD", htf_low=1.0950,
                          protection=Protection(atr_trail_enabled=True), target_rr=2.0)
    bot = Bot(adapter=ad, dry_run=False, max_open=10, magic=7,
              group_factory=lambda rec: group)
    bot.groups["cycle-1"] = group
    return bot, group


def rec(lots):
    return {"strategy": "seq_engulfing", "symbol": "EURUSD", "side": "BUY", "lots": lots, "sl": 1.0950,
            "tp": 0.0}


def run(coro):
    return asyncio.run(coro)


def test_fills_join_the_group_with_a_weighted_average():
    ad = FakeAd()
    bot, group = make_bot(ad)
    run(bot._place(rec(0.10)))
    run(bot._place(rec(0.30)))
    assert group.open_lots == pytest.approx(0.40)
    assert group.average_entry == pytest.approx((0.10 * 1.1000 + 0.30 * 1.1010) / 0.40)


def test_stop_out_closes_every_child_at_the_broker():
    ad = FakeAd()
    bot, group = make_bot(ad)
    run(bot._place(rec(0.10)))
    run(bot._place(rec(0.30)))
    reason = run(bot.manage_group("cycle-1", high=1.0960, low=1.0940, close=1.0949, atr=0.002))
    assert reason == "SL"
    assert sorted(ad.closed) == sorted([(100, 0.10), (101, 0.30)])
    assert group.closed is True


def test_failed_broker_close_keeps_the_group_open_fail_closed():
    ad = FakeAd(fail_close_for={101})
    bot, group = make_bot(ad)
    run(bot._place(rec(0.10)))
    run(bot._place(rec(0.30)))
    reason = run(bot.manage_group("cycle-1", high=1.0960, low=1.0940, close=1.0949, atr=0.002))
    assert reason is None
    assert group.closed is False and group.open_lots == pytest.approx(0.30)   # only the refused child is still open
    assert [c.ticket for c in group.children] == [101]
    assert (100, 0.10) in ad.closed


def test_target_closes_the_group_intrabar():
    ad = FakeAd()
    bot, group = make_bot(ad)
    run(bot._place(rec(0.10)))
    target = group.target
    reason = run(bot.manage_group("cycle-1", high=target + 0.0001, low=1.0990, close=1.1050, atr=0.002))
    assert reason == "TP" and group.closed


def test_no_group_means_the_order_path_is_unchanged():
    ad = FakeAd()
    bot = Bot(adapter=ad, dry_run=False, max_open=10, magic=7)
    out = run(bot._place(rec(0.10)))
    assert out["executed"] is True and "group_id" not in out


def test_a_list_of_signals_from_one_bar_places_each_order_with_its_own_key():
    import pandas as pd

    class Sym:
        name = "EURUSD"

        async def candles(self, adapter, tf, count):
            idx = pd.date_range("2026-01-05 00:00", periods=3, freq="5min")
            return pd.DataFrame({"open": 1.1, "high": 1.1, "low": 1.1, "close": 1.1}, index=idx)

    class Strat:
        name = "seq_ocl"
        symbol = Sym()
        timeframe = "M5"
        count = 3

        def signal(self, df):
            base = {"side": "BUY", "lots": 0.10, "sl": 1.0950, "tp": 0.0}
            return [{**base, "order_key": "a|1.1000"}, {**base, "order_key": "b|1.1000"}]

    ad = FakeAd()
    seen = []
    bot = Bot(adapter=ad, dry_run=False, max_open=10, magic=7, on_seen=lambda k: seen.append(k))
    bot.add(Strat())
    results = asyncio.run(bot.run_once())
    assert [r["executed"] for r in results] == [True, True]
    strategy_keys = [k for k in seen if k.startswith("seq_ocl|")]     # setup keys are checked elsewhere
    assert len(set(strategy_keys)) == 2 and all(k.endswith(("|a|1.1000", "|b|1.1000")) for k in strategy_keys)
