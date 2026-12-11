"""Runner wiring for the ladder path (plan 6.5 and 6.6): risk of open groups, the ladder sizer, the group
factory, the ladder context, and the fail-closed cases. Fake adapter: no broker, no state files."""
import pytest

from algolab.framework.personal import PersonalRules
from algolab.framework.protect import Protection
from algolab.framework.strategies.ladder.group import PositionGroup
from algolab.framework.strategies.seq.strategies import LadderContext
from algolab.live import framework_runner as FR
from algolab.live.adapter import AdapterError


class FakeAd:
    def __init__(self, rates=None, free=1000.0, margin=1.0, tick_mid=1.0):
        self.rates = rates or {}           # pair -> mid, missing pair raises AdapterError
        self.free = free
        self.margin = margin
        self.tick_mid = tick_mid

    def symbol_info(self, sym):
        return {"contract_size": 100_000.0, "volume_min": 0.01, "volume_step": 0.01,
                "volume_max": 50.0, "digits": 5, "filling_mode": 0}

    def tick(self, sym):
        if sym in self.rates:
            return {"bid": self.rates[sym], "ask": self.rates[sym]}
        raise AdapterError(f"no tick for {sym}")

    def account_currency(self):
        return "USD"

    def margin_for(self, sym, side, lots):
        return self.margin * lots

    def free_margin(self):
        return self.free


def group(gid="seq_ocl|EURUSD|t1", htf_low=1.0900, children=((1, 0.10, 1.1000),)):
    g = PositionGroup(group_id=gid, symbol="EURUSD", htf_low=htf_low, protection=Protection(),
                      pip=0.0001, ltf="M5")
    for ticket, lots, price in children:
        g.add_fill(ticket=ticket, lots=lots, price=price, stop=htf_low)   # broker stop (audit A6)
    return g


def ladder_rec(lots=0.10, sl=1.0900):
    return {"symbol": "EURUSD", "side": "BUY", "lots": lots, "sl": sl, "tp": 0.0, "ladder": True}


# ---- open planned risk ----

def test_open_planned_risk_is_distance_times_lots_times_contract_times_rate():
    ad = FakeAd(rates={"EURUSD": 1.1})                 # quote USD: rate 1.0
    g = group(children=((1, 0.10, 1.1000), (2, 0.20, 1.1000)))
    # distance 1.1000 - 1.0900 = 0.0100; lots 0.30; contract 100000
    assert FR.open_planned_risk(ad, {g.group_id: g}, "USD") == pytest.approx(0.01 * 0.30 * 100_000)


def test_open_planned_risk_ignores_closed_and_empty_groups():
    ad = FakeAd(rates={"EURUSD": 1.1})
    empty = group(gid="a", children=())
    assert FR.open_planned_risk(ad, {"a": empty}, "USD") == 0.0


def test_open_planned_risk_is_infinite_without_a_conversion_rate():
    ad = FakeAd(rates={})                               # quote EUR is not USD and no pair exists
    g = group()
    g.symbol = "EURGBP"
    assert FR.open_planned_risk(ad, {g.group_id: g}, "USD") == float("inf")


# ---- ladder sizer ----

def _plan(ad, rec, info, guard, max_margin_use, exposure=None, news=()):
    return FR._ladder_plan(ad, rec, info, guard, max_margin_use, entry=1.1, equity=10_000.0,
                           account_ccy="USD", now=None, exposure=exposure or (lambda: (0.0, 0.0, 0)), news=news)


def test_ladder_plan_passes_the_ladder_lots_and_broker_stop():
    plan = _plan(FakeAd(), ladder_rec(lots=0.10, sl=1.09), FakeAd().symbol_info("EURUSD"), None, 0.5)
    assert plan == {"lots": 0.10, "sl": 1.09, "tp": 0.0}


def test_ladder_plan_runs_the_flat_prop_check_with_the_child_risk():
    seen = {}

    class Guard:
        def check_entry(self, ts, equity, n_open, risk, **kw):
            seen.update(risk=risk, n_open=n_open, **kw)
            return False, "prop: daily loss room is used up"
    plan = _plan(FakeAd(), ladder_rec(lots=0.10, sl=1.09), FakeAd().symbol_info("EURUSD"), Guard(), 0.5,
                 exposure=lambda: (5.0, 0.3, 2))
    assert plan == {"skip": "prop: daily loss room is used up"}
    # entry 1.1 to stop 1.09 = 0.01 x 0.10 lots x 100000 x rate 1.0 = 100
    assert seen["risk"] == pytest.approx(100.0)
    assert seen["n_open"] == 2 and seen["symbol"] == "EURUSD"
    assert seen["open_risk"] == 5.0 and seen["open_lots"] == 0.3


def test_ladder_plan_refuses_when_margin_exceeds_the_share_of_free_margin():
    ad = FakeAd(free=100.0, margin=60.0)                # 2.0 lots -> margin 120 > 50% of 100 free
    plan = _plan(ad, ladder_rec(lots=2.0), ad.symbol_info("EURUSD"), None, 0.5)
    assert "exceeds" in plan["skip"]


def test_ladder_plan_returns_none_below_the_volume_minimum():
    ad = FakeAd()
    assert _plan(ad, ladder_rec(lots=0.005), ad.symbol_info("EURUSD"), None, 0.5) is None


def test_ladder_plan_fails_closed_when_margin_is_unknown():
    class NoMargin(FakeAd):
        def margin_for(self, *a):
            raise AdapterError("margin unavailable")
    ad = NoMargin()
    plan = _plan(ad, ladder_rec(), ad.symbol_info("EURUSD"), None, 0.5)
    assert plan["skip"].startswith("margin unknown (fail closed)")


# ---- group factory ----

def test_group_factory_ignores_fills_that_are_not_ladder_children():
    factory = FR.make_group_factory({}, None, {})
    assert factory({"symbol": "EURUSD", "group_id": "x"}) is None
    assert factory({"symbol": "EURUSD", "ladder": True}) is None


def test_group_factory_creates_one_group_per_group_id_and_reuses_it():
    cfg = {"protect": {}}
    personal = PersonalRules.from_dict(_personal_rules())
    groups = {}
    factory = FR.make_group_factory(cfg, personal, groups)
    rec = {"symbol": "EURUSD", "ladder": True, "group_id": "seq_ocl|EURUSD|t1",
           "htf_low": 1.09, "ltf": "M5", "atr_period": 14}
    first = factory(rec)
    assert isinstance(first, PositionGroup) and first.group_id == "seq_ocl|EURUSD|t1"
    groups[first.group_id] = first
    assert factory(rec) is first


# ---- personal settings and ladder context ----

def _personal_rules(**over):
    rules = {
        "per_cycle_loss_ceiling_pct": 0.5, "per_order_max_loss_pct": 0.4, "portfolio_cap_pct": 8.0,
        "per_symbol_cap_pct": 2.5, "aggressive_share_pct": 60, "aggressive_share_min_pct": 50,
        "aggressive_share_max_pct": 80, "internal_buffer_pct": 8.0,
        "sizing_stop_buffer_pct": 0.05, "spread_window_bars": 100, "spread_limit_mult": 1.5,
        "peg_tick_size_ticks": 1, "peg_bid_fraction": 0.5, "peg_max_attempts": 3, "peg_wait_seconds": 5, "peg_topup_attempts": 2,
        "target_rr": None, "max_open_lots_per_instrument": None,
    }
    rules.update(over)
    return rules


def test_ladder_context_takes_the_personal_settings_and_the_broker_spec():
    personal = PersonalRules.from_dict(_personal_rules())
    ctx = FR._ladder_context(FakeAd(rates={}), "EURUSD", personal, equity=10_000.0, account_ccy="USD",
                             allocation_pct=2.5, buffer_room=0.05, atr_multiplier=1.0)
    assert isinstance(ctx, LadderContext)
    assert ctx.loss_ceiling == pytest.approx(0.005) and ctx.per_order_cap == pytest.approx(0.004)
    assert ctx.aggressive_share == pytest.approx(0.60) and ctx.buffer_room == 0.05
    assert ctx.spec.contract_size == 100_000.0 and ctx.spec.rate == 1.0


def test_ladder_context_is_none_without_a_conversion_rate():
    personal = PersonalRules.from_dict(_personal_rules())
    ad = FakeAd(rates={})
    assert FR._ladder_context(ad, "EURGBP", personal, 10_000.0, "USD", 2.5, 0.05, atr_multiplier=1.0) is None


def test_seq_strategy_is_not_built_when_personal_settings_are_invalid():
    cfg = FR.load_config()
    cfg = {**cfg, "enabled": True, "strategies": [s for s in cfg["strategies"] if s["type"].startswith("seq_")]}
    bot, objs = FR.build_bot(FakeAd(), {"dry_run": True}, ["EURUSD"], 10_000.0, cfg, "USD",
                             tracked={}, personal=None, groups={})
    assert objs == {}
