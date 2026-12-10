"""Plan 6.10 bounded peg entry and the adapter's order_fill reader (plan 6.9). Fake broker, no MT5."""
import asyncio
import types

import pytest

from algolab.live import adapter as A
from algolab.live import peg

EPS_PX = 1e-9


# ---- pure rules ------------------------------------------------------------------------------
def test_buy_pegs_one_tick_above_the_bid():
    assert peg.peg_price("BUY", 1.10000, 1.10020, 1.10010, 0.0010, 0.00001, 5) == pytest.approx(1.10001)


def test_buy_stays_at_the_bid_when_one_tick_up_reaches_the_ask():
    assert peg.peg_price("BUY", 1.10000, 1.10001, 1.10000, 0.0010, 0.00001, 5) == pytest.approx(1.10000)


def test_buy_above_reference_plus_spread_limit_is_refused():
    # bid already 0.0030 above the reference, the cap is reference + 0.0010
    assert peg.peg_price("BUY", 1.10300, 1.10320, 1.10000, 0.0010, 0.00001, 5) is None


def test_sell_pegs_one_tick_below_the_ask():
    assert peg.peg_price("SELL", 1.10000, 1.10020, 1.10010, 0.0010, 0.00001, 5) == pytest.approx(1.10019)


def test_sell_stays_at_the_ask_when_one_tick_down_reaches_the_bid():
    assert peg.peg_price("SELL", 1.10000, 1.10001, 1.10000, 0.0010, 0.00001, 5) == pytest.approx(1.10001)


def test_sell_below_reference_minus_spread_limit_is_refused():
    assert peg.peg_price("SELL", 1.09600, 1.09620, 1.10000, 0.0010, 0.00001, 5) is None


def test_without_depth_the_child_is_the_whole_remainder():
    assert peg.child_lots(0.07, 0.5, 0.01, 0.01, None) == pytest.approx(0.07)


def test_with_depth_the_child_is_capped_at_half_the_best_level_volume():
    assert peg.child_lots(1.0, 0.5, 0.01, 0.01, 0.12) == pytest.approx(0.06)
    assert peg.child_lots(0.04, 0.5, 0.01, 0.01, 0.50) == pytest.approx(0.04)   # remainder is the smaller


def test_child_is_rounded_down_to_the_step():
    assert peg.child_lots(0.07, 0.5, 0.01, 0.01, 0.075) == pytest.approx(0.03)


def test_child_below_the_broker_minimum_is_refused():
    assert peg.child_lots(0.005, 0.5, 0.01, 0.01, None) is None   # rounds to 0.00


def test_rules_come_from_the_personal_settings():
    p = types.SimpleNamespace(peg_tick_size_ticks=1, peg_bid_fraction=0.5, peg_max_attempts=3,
                              peg_wait_seconds=5, spread_limit_mult=1.5, peg_topup_attempts=2)
    r = peg.PegRules.from_personal(p)
    assert (r.tick_size_ticks, r.bid_fraction, r.max_attempts, r.wait_seconds, r.spread_limit_mult,
            r.topup_attempts) == (1, 0.5, 3, 5.0, 1.5, 2)


# ---- executor against a scripted broker -------------------------------------------------------
class ScriptedAd:
    """fills[i] is what order_fill reports after placement i: ("filled", volume) | ("pending", 0.0) |
    ("canceled", 0.0) | ("partial", volume). cancel_fail raises on cancel."""

    def __init__(self, fills, depth=0.5, bid=1.10000, ask=1.10020, cancel_fail=False, position=7001):
        self.fills, self.depth, self.bid, self.ask = list(fills), depth, bid, ask
        self.cancel_fail, self.position = cancel_fail, position
        self.placed, self.cancelled, self.cur = [], [], None
        self.reads = 0

    def symbol_info(self, sym):
        return {"digits": 5, "volume_min": 0.01, "volume_step": 0.01, "contract_size": 100000.0}

    def best_level_volume(self, sym, side):
        return self.depth

    def tick(self, sym):
        return {"bid": self.bid, "ask": self.ask}

    def limit_order(self, sym, side, lots, price, sl, tp, magic, deviation):
        self.placed.append({"side": side, "lots": lots, "price": price})
        self.cur = len(self.placed)
        return {"order": 500 + self.cur, "price": price}

    def order_fill(self, order):
        i = order - 500 - 1
        state, vol = self.fills[i]
        if state == "filled":
            return {"state": "FILLED", "filled": vol, "volume": vol, "position": self.position, "price": 1.10015}
        if state == "partial":
            return {"state": "PENDING", "filled": vol, "volume": 0.02, "position": self.position, "price": 1.10015}
        if state == "canceled":
            return {"state": "CANCELED", "filled": 0.0, "volume": 0.02, "position": None, "price": None}
        return {"state": "PENDING", "filled": 0.0, "volume": 0.02, "position": None, "price": None}

    def cancel_order(self, order):
        if self.cancel_fail:
            raise A.AdapterError("cancel order failed: retcode 10013")
        self.cancelled.append(order)
        return True


def rec(side="BUY", lots=0.04, ref=1.10010):
    return {"symbol": "EURUSD", "side": side, "lots": lots, "entry": ref, "sl": 1.0990, "tp": 0.0}


RULES = peg.PegRules(tick_size_ticks=1, bid_fraction=0.5, max_attempts=3, wait_seconds=0, spread_limit_mult=1.5,
                     topup_attempts=2)


def run(ad, r=None, record=None, rules=RULES):
    ex = peg.make_executor(ad, rules, magic=1, deviation=20, wait=lambda s: asyncio.sleep(0))
    return asyncio.run(ex(record or rec()))


def test_a_child_fills_at_the_pegged_price_and_the_position_is_the_ticket():
    ad = ScriptedAd([("filled", 0.04)])
    out = run(ad)
    assert out["ok"] and out["ticket"] == 7001 and out["volume"] == pytest.approx(0.04)
    assert out["partial"] is False
    assert ad.placed == [{"side": "BUY", "lots": pytest.approx(0.04), "price": pytest.approx(1.10001)}]
    assert ad.cancelled == []


def test_unfilled_after_three_placements_is_refused_and_each_is_cancelled_first():
    ad = ScriptedAd([("pending", 0), ("pending", 0), ("pending", 0)])
    out = run(ad)
    assert out["ok"] is False and "unfilled after 3 placements" in out["why"]
    assert len(ad.placed) == 3 and len(ad.cancelled) == 3


def test_reprices_only_after_a_clean_cancel():
    ad = ScriptedAd([("canceled", 0), ("filled", 0.02)])
    ticks = iter([(1.10000, 1.10020), (1.10005, 1.10025)])
    ad.tick = lambda sym: dict(zip(("bid", "ask"), next(ticks)))
    out = run(ad)
    assert out["ok"]
    assert [p["price"] for p in ad.placed] == [pytest.approx(1.10001), pytest.approx(1.10006)]


def test_a_partial_fill_stops_at_once():
    ad = ScriptedAd([("partial", 0.005), ("filled", 0.02)])
    out = run(ad)
    assert out["ok"] and out["partial"] is True and out["volume"] == pytest.approx(0.005)
    assert len(ad.placed) == 1 and ad.cancelled == [501]


def test_a_failed_cancel_raises_and_places_nothing_else():
    ad = ScriptedAd([("pending", 0), ("filled", 0.02)], cancel_fail=True)
    with pytest.raises(A.AdapterError, match="cancel order failed"):
        run(ad)
    assert len(ad.placed) == 1


def test_missing_depth_gives_a_child_of_the_remaining_size():
    ad = ScriptedAd([("filled", 0.04)], depth=None)
    out = run(ad)
    assert out["ok"] and ad.placed[0]["lots"] == pytest.approx(0.04) and out["partial"] is False


def test_sell_is_the_mirror_and_pegs_below_the_ask():
    ad = ScriptedAd([("filled", 0.02)])
    run(ad, record=rec(side="SELL", ref=1.10000))
    assert ad.placed[0]["side"] == "SELL" and ad.placed[0]["price"] == pytest.approx(1.10019)


def test_a_price_beyond_the_spread_cap_is_refused_without_an_order():
    ad = ScriptedAd([("filled", 0.02)], bid=1.10500, ask=1.10520)
    out = run(ad, record=rec(ref=1.10000))
    assert out["ok"] is False and "beyond the reference price" in out["why"]
    assert ad.placed == []


def test_entries_are_refused_when_personal_settings_are_invalid():
    ad = ScriptedAd([("filled", 0.02)])
    out = run(ad, rules=None)
    assert out["ok"] is False and "fail closed" in out["why"] and ad.placed == []


def test_a_filled_order_with_no_position_id_raises_state_unknown():
    ad = ScriptedAd([("filled", 0.02)], position=None)
    with pytest.raises(A.AdapterError, match="state unknown"):
        run(ad)


# ---- adapter order_fill against a fake MT5 -----------------------------------------------------
def fake_mt5(live=(), hist=(), deals=()):
    o = lambda **kw: types.SimpleNamespace(**kw)
    return types.SimpleNamespace(
        ORDER_STATE_PLACED=1, ORDER_STATE_FILLED=2, ORDER_STATE_CANCELED=3, ORDER_STATE_EXPIRED=5,
        ORDER_STATE_REJECTED=6, DEAL_ENTRY_IN=0,
        orders_get=lambda **k: list(live),
        history_orders_get=lambda **k: list(hist),
        history_deals_get=lambda **k: list(deals),
        last_error=lambda: (0, "ok"),
    )


def adapter(mt5):
    ad = A.Mt5Adapter()
    ad.mt5 = mt5
    return ad


def test_a_live_order_reports_its_filled_volume():
    live = [types.SimpleNamespace(volume_initial=0.02, volume_current=0.005)]
    out = adapter(fake_mt5(live=live)).order_fill(9)
    assert out["state"] == "PENDING" and out["filled"] == pytest.approx(0.015) and out["position"] is None


def test_a_filled_order_reports_position_and_average_entry_price():
    hist = [types.SimpleNamespace(state=2, volume_initial=0.02, volume_current=0.0, position_id=7001)]
    deals = [types.SimpleNamespace(entry=0, volume=0.01, price=1.1000),
             types.SimpleNamespace(entry=0, volume=0.01, price=1.1002),
             types.SimpleNamespace(entry=1, volume=0.02, price=1.1100)]     # an exit deal is not the entry
    out = adapter(fake_mt5(hist=hist, deals=deals)).order_fill(9)
    assert out["state"] == "FILLED" and out["filled"] == pytest.approx(0.02) and out["position"] == 7001
    assert out["price"] == pytest.approx(1.1001)


def test_a_cancelled_order_with_nothing_filled_reports_zero():
    hist = [types.SimpleNamespace(state=3, volume_initial=0.02, volume_current=0.02, position_id=0)]
    out = adapter(fake_mt5(hist=hist)).order_fill(9)
    assert out == {"state": "CANCELED", "filled": 0.0, "volume": 0.02, "position": None, "price": None}


def test_an_unknown_order_reports_unknown_not_filled():
    assert adapter(fake_mt5()).order_fill(9)["state"] == "UNKNOWN"


# ---- wiring: the entry mode decides the executor -----------------------------------------------
def test_build_bot_attaches_the_peg_executor_in_peg_mode_only():
    from algolab.live import framework_runner as FR
    ad = ScriptedAd([("filled", 0.02)])
    cfg = {"timeframe": "M5", "max_open": 1, "magic": 1, "deviation_points": 20, "strategies": [],
           "enabled": True}
    personal = types.SimpleNamespace(peg_tick_size_ticks=1, peg_bid_fraction=0.5, peg_max_attempts=3,
                                     peg_wait_seconds=5, spread_limit_mult=1.5, peg_topup_attempts=2, portfolio_cap_pct=8.0,
                                     target_rr=None, per_symbol_cap_pct=2.5, per_order_max_loss_pct=0.4,
                                     aggressive_share_pct=60.0, aggressive_share_min_pct=50.0,
                                     aggressive_share_max_pct=80.0, internal_buffer_pct=8.0,
                                     sizing_stop_atr_mult=1.0, sizing_stop_buffer_pct=0.05,
                                     spread_window_bars=100, per_cycle_loss_ceiling_pct=0.5,
                                     max_open_lots_per_instrument=None)
    bot, _ = FR.build_bot(ad, {"dry_run": False}, [], 10000.0, cfg, "USD", {}, personal=personal,
                          entry_mode="peg")
    assert bot.entry_executor is not None
    bot, _ = FR.build_bot(ad, {"dry_run": False}, [], 10000.0, cfg, "USD", {}, personal=personal,
                          entry_mode="market")
    assert bot.entry_executor is None
    with pytest.raises(ValueError):
        FR.build_bot(ad, {"dry_run": False}, [], 10000.0, cfg, "USD", {}, personal=personal,
                     entry_mode="limit")


# ---- remainders and top-ups (plan 6.10) ---------------------------------------------------------
from algolab.framework.bot import Bot  # noqa: E402


def stored():
    return peg.load_remainders()


def test_an_unfilled_entry_is_kept_for_the_next_cycle_with_its_full_size():
    ad = ScriptedAd([("pending", 0), ("pending", 0), ("pending", 0)])
    run(ad)
    [it] = stored()
    assert it["lots"] == pytest.approx(0.04) and it["cycles_left"] == 2 and it["group_id"] is None


def test_a_child_fill_leaves_the_rest_as_a_remainder():
    ad = ScriptedAd([("filled", 0.02)])
    run(ad)
    [it] = stored()
    assert it["lots"] == pytest.approx(0.02)


def test_a_full_fill_leaves_nothing_to_send():
    ad = ScriptedAd([("filled", 0.02)])
    run(ad, record=rec(lots=0.02))
    assert stored() == []


class TopupBot:
    """Stand-in for the Bot's remainder path: calls the peg executor directly, records what it was given."""

    def __init__(self, ex, seen_cycles=None):
        self.ex, self.calls = ex, []
        self.seen_cycles = seen_cycles

    async def place_remainder(self, rec):
        self.calls.append(dict(rec))
        if self.seen_cycles is not None:
            self.seen_cycles.append([it["cycles_left"] for it in stored()])
        out = await self.ex(rec)
        return {**rec, "executed": bool(out.get("ok")), "why": out.get("why")}


def test_a_top_up_sends_the_whole_remainder_at_its_own_size_and_clears_it():
    ad = ScriptedAd([("filled", 0.02), ("filled", 0.02)])
    run(ad)                                              # parent: 0.02 filled, remainder 0.02 left
    bot = TopupBot(peg.make_executor(ad, RULES, 1, 20, wait=lambda s: asyncio.sleep(0)))
    res = asyncio.run(peg.run_topups(bot))
    assert len(bot.calls) == 1 and bot.calls[0]["lots"] == pytest.approx(0.02)
    assert ad.placed[-1]["lots"] == pytest.approx(0.02)  # the whole remainder, not re-sized
    assert res[0]["executed"] is True and stored() == []


def test_each_cycle_uses_one_attempt_and_the_attempt_is_written_before_sending():
    ad = ScriptedAd([("pending", 0)] * 9)                # 3 placements per cycle, 3 cycles
    run(ad)                                              # remainder with 2 attempts
    seen = []
    bot = TopupBot(peg.make_executor(ad, RULES, 1, 20, wait=lambda s: asyncio.sleep(0)), seen_cycles=seen)
    asyncio.run(peg.run_topups(bot))
    assert seen == [[1]] and stored()[0]["cycles_left"] == 1
    asyncio.run(peg.run_topups(bot))
    assert seen[-1] == [0] and stored()[0]["cycles_left"] == 0


def test_a_remainder_with_no_attempts_left_is_dropped_and_not_sent():
    ad = ScriptedAd([("pending", 0)] * 6)
    run(ad, rules=peg.PegRules(1, 0.5, 3, 0, 1.5, topup_attempts=1))
    bot = TopupBot(peg.make_executor(ad, RULES, 1, 20, wait=lambda s: asyncio.sleep(0)))
    asyncio.run(peg.run_topups(bot))                     # uses the one attempt
    asyncio.run(peg.run_topups(bot))                     # none left: dropped
    assert len(bot.calls) == 1 and stored() == []


def test_remainders_survive_a_restart():
    ad = ScriptedAd([("filled", 0.02)])
    run(ad)
    assert peg.load_remainders() == stored() and stored()[0]["lots"] == pytest.approx(0.02)


def test_a_top_up_is_refused_without_an_executor_and_in_dry_run():
    class Ad(ScriptedAd):
        async def open_positions(self):
            return 0
    ad = Ad([("filled", 0.02)])
    bot = Bot(adapter=ad, dry_run=False, max_open=5, magic=1, deviation=20)
    out = asyncio.run(bot.place_remainder(rec()))
    assert out["executed"] is False and "no entry executor" in out["why"]
    dry = Bot(adapter=ad, dry_run=True, max_open=5, magic=1, deviation=20)
    assert asyncio.run(dry.place_remainder(rec()))["why"] == "dry run"


class _Grp:
    def __init__(self, gid, closed=False):
        self.group_id, self.closed, self.fills = gid, closed, []

    def add_fill(self, ticket, lots, price, stop=None):
        self.fills.append((ticket, lots, price))


class _OpenAd(ScriptedAd):
    async def open_positions(self):
        return 0


def _topup_bot(ad, groups, factory=None):
    return Bot(adapter=ad, dry_run=False, max_open=5, magic=1, deviation=20, groups=groups, group_factory=factory,
               entry_executor=peg.make_executor(ad, RULES, 1, 20, wait=lambda s: asyncio.sleep(0)))


def test_a_top_up_for_a_closed_group_is_refused():
    ad = _OpenAd([("filled", 0.02)])
    bot = _topup_bot(ad, {"G1": _Grp("G1", closed=True)})
    out = asyncio.run(bot.place_remainder({**rec(), "group_id": "G1", "started": True}))
    assert out["executed"] is False and "group G1 is not open" in out["why"] and ad.placed == []


def test_a_top_up_for_a_started_group_that_is_gone_is_refused():
    ad = _OpenAd([("filled", 0.02)])
    bot = _topup_bot(ad, {})
    out = asyncio.run(bot.place_remainder({**rec(), "group_id": "G1", "started": True}))
    assert out["executed"] is False and "group G1 is not open" in out["why"] and ad.placed == []


def test_a_top_up_of_an_entry_that_never_filled_opens_its_group_on_its_first_fill():
    """Regression (found in the live-cycle simulation): a ladder entry whose first child never filled has no
    group yet, so its remainder was refused forever. The first top-up fill must create the group."""
    ad = _OpenAd([("filled", 0.02)])
    made = []

    def factory(r):
        if not r.get("ladder"):
            return None
        g = _Grp(r["group_id"])
        made.append(g)
        return g
    bot = _topup_bot(ad, {}, factory)
    out = asyncio.run(bot.place_remainder({**rec(), "group_id": "G2", "started": False, "ladder": True,
                                           "htf_low": 1.09, "ltf": "M5"}))
    assert out["executed"] is True and out["group_id"] == "G2"
    assert "G2" in bot.groups and made[0].fills and made[0].fills[0][0] == 7001


def test_a_top_up_of_an_entry_that_never_filled_without_group_context_is_refused():
    ad = _OpenAd([("filled", 0.02)])
    bot = _topup_bot(ad, {})
    out = asyncio.run(bot.place_remainder({**rec(), "group_id": "G2", "started": False}))
    assert out["executed"] is False and "context missing" in out["why"] and ad.placed == []


def test_a_remainder_keeps_the_group_context_and_whether_a_child_filled():
    ad = ScriptedAd([("pending", 0)] * 3)
    run(ad, record={**rec(), "group_id": "G3", "ladder": True, "htf_low": 1.09, "ltf": "M5"})
    [it] = stored()
    assert it["started"] is False and it["ladder"] is True and it["htf_low"] == 1.09 and it["ltf"] == "M5"


def test_a_partial_child_fill_marks_the_group_as_started():
    ad = ScriptedAd([("filled", 0.02)])
    run(ad, record={**rec(), "group_id": "G4", "ladder": True, "htf_low": 1.09, "ltf": "M5"})
    [it] = stored()
    assert it["started"] is True and it["group_id"] == "G4"


def test_a_top_up_joins_its_open_group():
    class Grp:
        def __init__(self):
            self.group_id, self.closed, self.fills = "G1", False, []

        def add_fill(self, ticket, lots, price, stop=None):
            self.fills.append((ticket, lots, price))

    class Ad(ScriptedAd):
        async def open_positions(self):
            return 0
    ad = Ad([("filled", 0.02)])
    g = Grp()
    bot = Bot(adapter=ad, dry_run=False, max_open=5, magic=1, deviation=20, groups={"G1": g},
              entry_executor=peg.make_executor(ad, RULES, 1, 20, wait=lambda s: asyncio.sleep(0)))
    out = asyncio.run(bot.place_remainder({**rec(), "group_id": "G1"}))
    assert out["executed"] is True and out["group_id"] == "G1"
    assert g.fills == [(7001, pytest.approx(0.02), pytest.approx(1.10015))]


def test_a_market_fill_joins_its_group_using_the_broker_fill_price():
    """Regression: market_order returns fill_price; a fill without a group is unmanaged (found in the replay)."""
    from algolab.framework.bot import Bot as _Bot

    class Grp:
        group_id, closed = "G9", False

        def __init__(self):
            self.fills = []

        def add_fill(self, ticket, lots, price, stop=None):
            self.fills.append((ticket, lots, price))

    class Ad:
        async def open_positions(self):
            return 0

        def market_order(self, symbol, side, lots, sl, tp, magic, deviation):
            return {"ticket": 42, "fill_price": 1.2345}

    g = Grp()
    bot = _Bot(adapter=Ad(), dry_run=False, max_open=5, magic=1, deviation=20, groups={"G9": g})
    bot.entry_executor = None
    rec = {**rec_for_market(), "group_id": "G9"}
    out = asyncio.run(bot._after_fill(rec, {"ticket": 42, "fill_price": 1.2345, "volume": 0.02}))
    assert out.get("group_error") is None and g.fills == [(42, 0.02, 1.2345)]


def rec_for_market():
    return {"symbol": "EURUSD", "side": "BUY", "lots": 0.02, "entry": 1.2340, "sl": 1.22, "tp": 0.0,
            "strategy": "seq_engulfing", "bar": None}
