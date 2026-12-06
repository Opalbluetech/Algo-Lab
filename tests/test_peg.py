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


def test_child_is_the_planned_fraction_rounded_down_to_the_step():
    assert peg.child_lots(0.07, 0.5, 0.01, 0.01, None) == pytest.approx(0.03)


def test_child_is_capped_by_the_best_level_volume():
    assert peg.child_lots(1.0, 0.5, 0.01, 0.01, 0.12) == pytest.approx(0.12)


def test_child_below_the_broker_minimum_is_refused():
    assert peg.child_lots(0.01, 0.5, 0.01, 0.01, None) is None   # 0.005 rounds to 0.00


def test_rules_come_from_the_personal_settings():
    p = types.SimpleNamespace(peg_tick_size_ticks=1, peg_bid_fraction=0.5, peg_max_attempts=3,
                              peg_wait_seconds=5, spread_limit_mult=1.5)
    r = peg.PegRules.from_personal(p)
    assert (r.tick_size_ticks, r.bid_fraction, r.max_attempts, r.wait_seconds, r.spread_limit_mult) == \
        (1, 0.5, 3, 5.0, 1.5)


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


RULES = peg.PegRules(tick_size_ticks=1, bid_fraction=0.5, max_attempts=3, wait_seconds=0, spread_limit_mult=1.5)


def run(ad, r=None, record=None, rules=RULES):
    ex = peg.make_executor(ad, rules, magic=1, deviation=20, wait=lambda s: asyncio.sleep(0))
    return asyncio.run(ex(record or rec()))


def test_a_child_fills_at_the_pegged_price_and_the_position_is_the_ticket():
    ad = ScriptedAd([("filled", 0.02)])
    out = run(ad)
    assert out["ok"] and out["ticket"] == 7001 and out["volume"] == pytest.approx(0.02)
    assert out["partial"] is False
    assert ad.placed == [{"side": "BUY", "lots": pytest.approx(0.02), "price": pytest.approx(1.10001)}]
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


def test_missing_depth_keeps_the_planned_child_size():
    ad = ScriptedAd([("filled", 0.02)], depth=None)
    out = run(ad)
    assert out["ok"] and ad.placed[0]["lots"] == pytest.approx(0.02)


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
                                     peg_wait_seconds=5, spread_limit_mult=1.5, portfolio_cap_pct=8.0,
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
