"""Audit A4: per_symbol_cap_pct and max_open_lots_per_instrument (config/risk.json) are enforced on every entry.
Audit A7: the personal buffer room (portfolio_cap_pct) is checked against the live exposure on each order, so
several orders in one cycle cannot each use all of it.

Fake adapter only. Tests use build_bot's gate (ladder orders and top-ups) and make_sizer (other orders)."""
import pytest

from algolab.framework.personal import PersonalRules
from algolab.framework.protect import Protection
from algolab.framework.strategies.ladder.group import PositionGroup
from algolab.live import framework_runner as FR
from algolab.live.adapter import AdapterError


class Ad:
    def __init__(self, rates=None):
        self.rates = rates or {}

    def symbol_info(self, sym):
        return {"contract_size": 100_000.0, "volume_min": 0.01, "volume_step": 0.01, "volume_max": 50.0,
                "digits": 5, "trade_mode": 4, "filling_mode": 0}

    def tick(self, sym):
        if sym in self.rates:
            return {"bid": self.rates[sym], "ask": self.rates[sym]}
        raise AdapterError(f"no tick for {sym}")

    def account_currency(self):
        return "USD"

    async def open_positions(self):
        return 0


def _rules(**over):
    rules = {
        "per_cycle_loss_ceiling_pct": 0.5, "per_order_max_loss_pct": 0.4, "portfolio_cap_pct": 8.0,
        "per_symbol_cap_pct": 2.5, "aggressive_share_pct": 60, "aggressive_share_min_pct": 50,
        "aggressive_share_max_pct": 80, "internal_buffer_pct": 8.0, "sizing_stop_atr_mult": 1.0,
        "sizing_stop_buffer_pct": 0.05, "spread_window_bars": 100, "spread_limit_mult": 1.5,
        "peg_tick_size_ticks": 1, "peg_bid_fraction": 0.5, "peg_max_attempts": 3, "peg_wait_seconds": 5,
        "peg_topup_attempts": 2, "target_rr": None, "max_open_lots_per_instrument": None,
    }
    rules.update(over)
    return rules


def _cfg():
    return {"enabled": True, "timeframe": "M1", "max_open": 3, "magic": 1, "deviation_points": 20,
            "max_lots": 0.5, "risk_per_trade": 0.005, "strategies": []}


def _bot(*, groups=None, tracked=None, equity=10_000.0, **rules):
    personal = PersonalRules.from_dict(_rules(**rules))
    bot, _objs = FR.build_bot(Ad(), {"dry_run": True}, ["EURUSD"], equity, _cfg(), "USD",
                              tracked={} if tracked is None else tracked, personal=personal,
                              groups={} if groups is None else groups)
    return bot


def _rec(symbol="EURUSD", lots=0.5, entry=1.10, sl=1.09):
    return {"symbol": symbol, "side": "BUY", "lots": lots, "entry": entry, "sl": sl, "tp": 0.0, "ladder": True}


def _group(symbol="EURUSD", gid="g1", lots=0.5, price=1.10, stop=1.09):
    g = PositionGroup(group_id=gid, symbol=symbol, htf_low=1.0, protection=Protection(), pip=0.0001, ltf="M5")
    g.add_fill(ticket=1, lots=lots, price=price, stop=stop)
    return g


# ---- A4: per-symbol caps ----

def test_a4_per_symbol_risk_cap_refuses_the_entry():
    bot = _bot(per_symbol_cap_pct=2.5)                          # 250 of 10,000
    ok, why = bot.gate(_rec(lots=0.3))                          # 0.01 x 0.3 x 100000 = 300
    assert ok is False and "per-symbol" in why


def test_a4_max_open_lots_per_instrument_refuses_the_entry():
    tracked = {"1": {"ticket": 1, "strategy": "x", "symbol": "EURUSD", "side": "BUY", "volume": 0.4,
                     "entry": 1.10, "sl": 1.10}}
    bot = _bot(tracked=tracked, per_symbol_cap_pct=10.0, max_open_lots_per_instrument=0.5)
    ok, why = bot.gate(_rec(lots=0.2))                          # 0.4 open + 0.2 = 0.6 > 0.5
    assert ok is False and "max_open_lots_per_instrument" in why


def test_a4_entry_inside_all_caps_passes():
    bot = _bot(per_symbol_cap_pct=10.0, max_open_lots_per_instrument=0.5)
    assert bot.gate(_rec(lots=0.2)) == (True, "ok")


def test_a4_null_lot_cap_means_no_lot_cap():
    bot = _bot(per_symbol_cap_pct=10.0, max_open_lots_per_instrument=None)
    assert bot.gate(_rec(lots=0.4)) == (True, "ok")


def test_a4_non_ladder_orders_go_through_the_same_caps_in_the_sizer():
    seen = []

    def caps(symbol, lots, risk):
        seen.append((symbol, lots, risk))
        return False, "per-symbol risk cap: test"
    ad = Ad(rates={"EURUSD": 1.1})
    sizer = FR.make_sizer(ad, 10_000.0, _cfg(), "USD", caps=caps)
    plan = sizer({"symbol": "EURUSD", "side": "BUY", "sl_dist": 0.01, "tp_dist": None})
    assert plan == {"skip": "per-symbol risk cap: test"}
    symbol, lots, risk = seen[0]
    assert symbol == "EURUSD" and lots > 0 and risk == pytest.approx(lots * 0.01 * 100_000)


# ---- A7: the buffer room is live, order by order ----

def test_a7_second_order_in_a_cycle_sees_the_first_orders_risk():
    # Portfolio cap 8 % of 10,000 = 800. The bot is built with no open risk (the cycle start).
    bot = _bot(per_symbol_cap_pct=10.0, portfolio_cap_pct=8.0)
    ok1, _ = bot.gate(_rec("EURUSD", lots=0.5))                 # 500 of 800: fits
    assert ok1 is True
    bot.groups["g1"] = _group("EURUSD", "g1", lots=0.5, price=1.10, stop=1.09)   # the first order fills
    ok2, why2 = bot.gate(_rec("GBPUSD", lots=0.5))              # 500 + 500 > 800: must refuse
    assert ok2 is False and "buffer room" in why2


def test_a7_the_portfolio_cap_applies_to_non_ladder_orders_too():
    bot = _bot(per_symbol_cap_pct=10.0, portfolio_cap_pct=8.0)
    bot.groups["g1"] = _group("EURUSD", "g1", lots=0.78, price=1.10, stop=1.09)  # 780 open
    ad = Ad(rates={"GBPUSD": 1.3})   # the sizer's order is 0.05 lots = 50 of risk: 780 + 50 > 800
    sizer = FR.make_sizer(ad, 10_000.0, _cfg(), "USD",
                          caps=lambda sym, lots, risk: FR.personal_entry_check(
                              ad, {}, bot.groups, "USD", 10_000.0,
                              PersonalRules.from_dict(_rules(per_symbol_cap_pct=10.0, portfolio_cap_pct=8.0)),
                              sym, lots, risk))
    plan = sizer({"symbol": "GBPUSD", "side": "BUY", "sl_dist": 0.01, "tp_dist": None})
    assert "skip" in plan and "buffer room" in plan["skip"]


def test_a7_unknown_open_risk_blocks_the_entry_fail_closed():
    bot = _bot(per_symbol_cap_pct=10.0)
    bot.groups["g1"] = _group("EURUSD", "g1", lots=0.1, price=1.10, stop=None)   # no broker stop: unknown
    ok, why = bot.gate(_rec("GBPUSD", lots=0.1))
    assert ok is False and "fail closed" in why
