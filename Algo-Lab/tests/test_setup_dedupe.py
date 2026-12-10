"""Two strategies that act on the same setup (same symbol, side and LTF bar) must not both open a position.

Found by the e2e replay: seq_ocl_sell_fail_top and seq_ocl_sell_fail_bottom share one OCL base and both fired
the same trade, so the account took the same risk twice. The Bot keys signals by strategy name, so it cannot
see this on its own. The setup key below is strategy-independent. Ladder orders (order_key) keep their own keys.
"""
import asyncio

import pandas as pd

from algolab.framework import Bot, ForexSymbol
from algolab.framework.strategies.base import Strategy
from algolab.live import adapter as A


class Buy(Strategy):
    def __init__(self, symbol, name, lots=0.1):
        self.name = name
        self._lots = lots
        super().__init__(symbol)

    def signal(self, df):
        return {"side": "BUY", "lots": self._lots, "sl": 1.09, "tp": 1.13}


class Ladder(Buy):
    """Ladder children: one signal list, one key per order on the same bar (order_key)."""

    def signal(self, df):
        return [{"side": "BUY", "lots": 0.1, "sl": 1.09, "tp": 1.13, "order_key": k} for k in ("a", "b")]


class Ad:
    def __init__(self):
        self.orders = []
        self.ticket = 100

    async def open_positions(self):
        return 0

    async def candles(self, symbol, tf_name, count):
        idx = pd.date_range("2024-01-01", periods=30, freq="5min")
        return pd.DataFrame({"open": 1.1, "high": 1.1, "low": 1.1, "close": 1.1, "volume": 1}, index=idx)

    def market_order(self, symbol, side, lots, sl, tp, magic, deviation):
        self.ticket += 1
        self.orders.append((symbol, side, lots))
        return {"ticket": self.ticket, "fill_price": 1.1001, "volume": lots}


def _run(bot):
    asyncio.run(bot.run_once())


def test_two_strategies_on_the_same_setup_open_one_position():
    ad = Ad()
    bot = Bot(adapter=ad, dry_run=False, max_open=5)
    bot.add(Buy(ForexSymbol("EURUSD"), "setup_a")).add(Buy(ForexSymbol("EURUSD"), "setup_b"))
    _run(bot)
    assert len(ad.orders) == 1


def test_the_first_strategy_in_order_wins_and_the_second_is_skipped():
    ad = Ad()
    bot = Bot(adapter=ad, dry_run=False, max_open=5)
    bot.add(Buy(ForexSymbol("EURUSD"), "setup_a", lots=0.1)).add(Buy(ForexSymbol("EURUSD"), "setup_b", lots=0.2))
    _run(bot)
    assert ad.orders == [("EURUSD", "BUY", 0.1)]


def test_a_different_side_on_the_same_bar_is_a_different_setup():
    class Sell(Buy):
        def signal(self, df):
            return {"side": "SELL", "lots": 0.1, "sl": 1.12, "tp": 1.08}

    ad = Ad()
    bot = Bot(adapter=ad, dry_run=False, max_open=5)
    bot.add(Buy(ForexSymbol("EURUSD"), "setup_a")).add(Sell(ForexSymbol("EURUSD"), "setup_b"))
    _run(bot)
    assert len(ad.orders) == 2


def test_a_different_symbol_is_a_different_setup():
    ad = Ad()
    bot = Bot(adapter=ad, dry_run=False, max_open=5)
    bot.add(Buy(ForexSymbol("EURUSD"), "setup_a")).add(Buy(ForexSymbol("GBPUSD"), "setup_b"))
    _run(bot)
    assert len(ad.orders) == 2


def test_the_setup_key_is_persisted_so_a_restart_does_not_repeat_it():
    persisted = []
    ad = Ad()
    bot = Bot(adapter=ad, dry_run=False, max_open=5, on_seen=lambda k: persisted.append(k))
    bot.add(Buy(ForexSymbol("EURUSD"), "setup_a"))
    _run(bot)
    setup = [k for k in persisted if k.startswith("setup|")]
    assert len(setup) == 1 and len(ad.orders) == 1

    # After a restart the persisted keys are loaded again: the same setup from another strategy is skipped.
    ad2 = Ad()
    bot2 = Bot(adapter=ad2, dry_run=False, max_open=5)
    bot2.seen = set(persisted)
    bot2.add(Buy(ForexSymbol("EURUSD"), "setup_b"))
    _run(bot2)
    assert ad2.orders == []


def test_ladder_orders_on_the_same_bar_keep_their_own_keys():
    ad = Ad()
    bot = Bot(adapter=ad, dry_run=False, max_open=5)
    bot.add(Ladder(ForexSymbol("EURUSD"), "ladder"))
    _run(bot)
    assert len(ad.orders) == 2


def test_two_ladders_emitting_the_same_children_open_each_child_once():
    """The replay case: both seq strategies emit the same ladder children (same order_key) on one bar."""
    ad = Ad()
    bot = Bot(adapter=ad, dry_run=False, max_open=5)
    bot.add(Ladder(ForexSymbol("EURUSD"), "ladder_a")).add(Ladder(ForexSymbol("EURUSD"), "ladder_b"))
    _run(bot)
    assert len(ad.orders) == 2
