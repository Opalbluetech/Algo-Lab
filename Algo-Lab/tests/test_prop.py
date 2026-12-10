"""Plan 6.7: funded-account rules. One refusal test per rule, in the plan's order, plus the reset and the
floating-equity and drawdown cases. Nothing here talks to a broker or the network."""
import copy
import json

import pytest

from algolab.framework import prop as PR
from algolab.framework.prop import ACTIVE, FAILED, PropError, PropRules

BASE = json.loads(PR.PROP_CONFIG.read_text())
MON = "2026-12-07 10:00"            # a Monday
FRI_LATE = "2026-12-11 21:00"       # Friday after the 20:00 UTC cut-off
SAT = "2026-12-12 10:00"


def cfg(**kw):
    c = copy.deepcopy(BASE)
    c.update({"allowed_instruments": ["XAUUSD", "EURUSD"], "drawdown_type": "static", "max_drawdown_pct": 10.0,
              "drawdown_basis": "equity"})
    c.update(kw)
    return c


def guard(**kw):
    return PR.guard_from_config(cfg(**kw), None)


def ready(**kw):
    g = guard(**kw)
    g.update(MON, 10000)
    return g


# ---- the config ----

def test_the_shipped_config_loads_and_allows_listed_pairs_only():
    rules = PropRules.from_dict(BASE)
    assert rules.firm == "FundingPips" and rules.account_size_usd == 10000
    assert rules.drawdown_type == "static" and rules.max_drawdown_pct == 8.0
    assert "XAUUSD" in rules.allowed_instruments
    g = guard_from_base()
    g.update(MON, 10000)
    assert g.check_entry(MON, 10000, 0, 0.0, symbol="EURUSD")[0]
    ok, why = g.check_entry(MON, 10000, 0, 0.0, symbol="GBPJPY")
    assert not ok and "allowed_instruments" in why


def guard_from_base():
    return PR.guard_from_config(copy.deepcopy(BASE), None)


def test_rule1_a_missing_required_field_is_prop_incomplete_and_refuses_entries():
    bad = cfg()
    del bad["daily_reset_ist"]
    g = PR.guard_from_config(bad, None)
    assert g.r is None
    ok, why = g.check_entry(MON, 10000, 0, 0.0, symbol="EURUSD")
    assert not ok and why.startswith("prop_incomplete")


def test_rule1_a_null_news_field_is_incomplete():
    bad = cfg()
    bad["news"]["fetch_time_ist"] = None
    assert PR.guard_from_config(bad, None).r is None


def test_an_invalid_drawdown_type_is_refused_not_guessed():
    with pytest.raises(PropError, match="static"):
        PropRules.from_dict({**cfg(), "drawdown_type": "dynamic"})


def test_xauusd_must_be_on_the_list_when_it_is_set():
    with pytest.raises(PropError, match="XAUUSD"):
        PropRules.from_dict({**cfg(), "allowed_instruments": ["EURUSD"]})


def test_unknown_keys_are_refused():
    with pytest.raises(PropError, match="unknown"):
        PropRules.from_dict({**cfg(), "max_dayly_loss_pct": 5})


# ---- rules 2 to 11 ----

def test_rule2_automation_must_be_allowed():
    g = ready(automation_allowed=False)
    ok, why = g.check_entry(MON, 10000, 0, 0.0, symbol="EURUSD")
    assert not ok and "automation" in why


def test_rule3_the_instrument_must_be_on_the_list():
    g = ready()
    ok, why = g.check_entry(MON, 10000, 0, 0.0, symbol="GBPJPY")
    assert not ok and "not in allowed_instruments" in why


def test_rule3_a_null_list_blocks_entries():
    g = ready(allowed_instruments=None)
    ok, why = g.check_entry(MON, 10000, 0, 0.0, symbol="EURUSD")
    assert not ok and "allowed_instruments is not set" in why


def test_rule4_no_entries_from_the_friday_cut_off_through_the_weekend():
    g = ready()
    assert not g.check_entry(FRI_LATE, 10000, 0, 0.0, symbol="EURUSD")[0]
    assert not g.check_entry(SAT, 10000, 0, 0.0, symbol="EURUSD")[0]
    assert g.check_entry(MON, 10000, 0, 0.0, symbol="EURUSD")[0]


def test_rule4_weekend_hold_when_allowed_removes_the_block():
    g = ready(weekend_hold_allowed=True)
    assert g.check_entry(SAT, 10000, 0, 0.0, symbol="EURUSD")[0]


def test_rule5_daily_room_used_up_refuses():
    g = ready()                                             # day start 10000; the account is still ACTIVE
    ok, why = g.check_entry("2026-12-07 11:00", 9500, 0, 0.0, symbol="EURUSD")   # 500 = the whole 5 % room
    assert not ok and "daily loss room" in why


def test_rule6_worst_case_must_fit_inside_the_eight_percent_buffer():
    g = ready()
    ok, why = g.check_entry(MON, 10000, 0, 50.0, symbol="EURUSD", open_risk=100.0)   # 150 > 8 % of 500 = 40
    assert not ok and "worst case" in why


def test_rule7_the_per_order_cap_applies():
    g = ready(per_order_max_pct=0.1)                        # cap = 0.1 % of 10000 = 10
    ok, why = g.check_entry(MON, 10000, 0, 20.0, symbol="EURUSD")   # 20 <= buffer 40, but > cap 10
    assert not ok and "per-order cap" in why


def test_rule8_consistency_one_day_over_30_percent_of_total_profit_refuses():
    g = guard()
    g.update("2026-12-07 02:00", 10000)                     # day start
    g.update("2026-12-07 11:00", 10400)                     # +400 today, +400 total: 100 % of total
    ok, why = g.check_entry("2026-12-07 11:00", 10400, 0, 0.0, symbol="EURUSD")
    assert not ok and "consistency" in why


def test_rule9_a_null_drawdown_type_refuses():
    g = ready(drawdown_type=None, drawdown_basis=None, max_drawdown_pct=None)
    ok, why = g.check_entry(MON, 10000, 0, 0.0, symbol="EURUSD")
    assert not ok and "drawdown_not_set" in why


def test_rule9_the_static_floor_fails_the_account():
    g = ready()
    g.update("2026-12-07 12:00", 8999)                      # floor 9000
    assert g.s.status == FAILED and "total loss limit" in g.s.fail_reason


def test_rule9_the_trailing_floor_follows_the_peak():
    g = ready(drawdown_type="trailing")
    g.update("2026-12-07 12:00", 10500)                     # peak; floor 9500
    g.update("2026-12-07 13:00", 9400)
    assert g.s.status == FAILED


def test_rule10_a_news_window_refuses_the_entry():
    g = ready()
    from pandas import Timestamp
    windows = [(Timestamp("2026-12-07T09:45"), Timestamp("2026-12-07T10:15"))]
    ok, why = g.check_entry(MON, 10000, 0, 0.0, symbol="EURUSD", news_windows=windows)
    assert not ok and "news blackout" in why


def test_rule11_max_positions_refuses():
    g = ready(max_positions=2)
    ok, why = g.check_entry(MON, 10000, 2, 0.0, symbol="EURUSD")
    assert not ok and "max open positions" in why


def test_rule11_max_lots_total_caps_the_lot_size():
    g = ready(max_lots_total=1.0)
    assert g.max_lots_for(10000, 10.0, open_lots=0.4) <= 0.6 + 1e-9


# ---- status, reset and the daily reset time ----

def test_failed_is_sticky_and_only_a_reset_clears_it():
    g = ready()
    g.update("2026-12-07 12:00", 8999)
    g.update("2026-12-07 12:30", 10000)
    assert g.s.status == FAILED
    assert "FAILED" in g.must_flatten(MON)
    g.reset(MON)
    assert g.s.status == ACTIVE


def test_floating_equity_counts_for_the_daily_limit():
    g = ready()
    g.update("2026-12-07 11:00", 9500)                      # equity only; no closed trade needed
    assert g.s.status == FAILED and "daily loss limit" in g.s.fail_reason


def test_the_day_resets_at_0300_ist_which_is_2130_utc_across_a_us_dst_change():
    g = guard()
    assert g.r.reset_utc.total_seconds() == 21 * 3600 + 30 * 60
    before = g._day(PR.utc_naive("2026-03-07 21:29"))         # 02:59 IST
    after = g._day(PR.utc_naive("2026-03-07 21:31"))          # 03:01 IST
    assert before != after
    assert g._day(PR.utc_naive("2026-03-08 21:29")) != g._day(PR.utc_naive("2026-03-08 21:31"))   # US DST day
    assert g._day(PR.utc_naive("2026-11-01 21:29")) != g._day(PR.utc_naive("2026-11-01 21:31"))


def test_must_flatten_at_the_friday_cut_off_when_weekend_hold_is_not_allowed():
    g = ready()
    assert g.must_flatten(FRI_LATE) == "weekend close"
    assert g.must_flatten(MON) is None
