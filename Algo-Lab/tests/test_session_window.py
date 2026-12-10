"""Owner session window (plan 6.7 rule 4): no new entries outside an IST window. Null = no window."""
import pandas as pd
import pytest

from algolab.framework import prop as P

BASE = dict(firm="FundingPips", phase="funded", account_size_usd=10000, max_daily_loss_pct=5.0,
            daily_reset_ist="03:00", profit_target_pct=10.0, min_trading_days=3, consistency_limit_pct=30.0,
            weekend_hold_allowed=False, automation_allowed=True,
            news={"scraper_enabled": False, "fetch_time_ist": "03:00", "stale_after_hours": 24,
                  "request_gap_seconds": 5},
            drawdown_type="static", max_drawdown_pct=8.0, drawdown_basis="equity",
            allowed_instruments=["EURUSD", "XAUUSD"])


def guard(window):
    return P.PropGuard(P.PropRules.from_dict({**BASE, "session_window_ist": window}))


def utc(s):
    return pd.Timestamp(s)                       # naive = UTC here


W = {"start": "13:30", "end": "20:00"}           # IST, i.e. 08:00-14:30 UTC


@pytest.mark.parametrize("ts,inside", [
    ("2026-12-07 08:00", True),                  # 13:30 IST, the start is included
    ("2026-12-07 10:00", True),                  # 15:30 IST
    ("2026-12-07 14:29", True),                  # 19:59 IST
    ("2026-12-07 14:30", False),                 # 20:00 IST, the end is excluded
    ("2026-12-07 07:59", False),                 # 13:29 IST
    ("2026-12-07 02:00", False),                 # 07:30 IST
])
def test_entries_follow_the_ist_window(ts, inside):
    assert guard(W).in_session_window(utc(ts)) is inside


def test_a_window_past_midnight_wraps():
    g = guard({"start": "22:00", "end": "06:00"})   # 22:00 IST to 06:00 IST = 16:30 UTC to 00:30 UTC
    assert g.in_session_window(utc("2026-12-07 17:00"))      # 22:30 IST
    assert g.in_session_window(utc("2026-12-07 00:10"))      # 05:40 IST
    assert not g.in_session_window(utc("2026-12-07 12:00"))  # 17:30 IST


def test_no_window_means_no_restriction():
    assert guard(None).in_session_window(utc("2026-12-07 02:00"))


def test_check_entry_refuses_outside_the_window_and_names_it():
    g = guard(W)
    ok, why = g.check_entry(utc("2026-12-07 02:00"), 10000.0, 0, 10.0, symbol="EURUSD")
    assert not ok and "session window 13:30-20:00 IST" in why
    assert g.check_entry(utc("2026-12-07 10:00"), 10000.0, 0, 10.0, symbol="EURUSD") == (True, "ok")


def test_the_window_does_not_force_open_positions_closed():
    assert guard(W).must_flatten(utc("2026-12-07 02:00")) is None


@pytest.mark.parametrize("bad", [
    "13:30-20:00", {"start": "13:30"}, {"start": "13:30", "end": "20:00", "tz": "UTC"},
    {"start": "25:00", "end": "20:00"}, {"start": "13:30", "end": "13:30"},
])
def test_a_malformed_window_is_refused(bad):
    with pytest.raises(P.PropError):
        P.PropRules.from_dict({**BASE, "session_window_ist": bad})


def test_the_shipped_config_has_no_window_yet():
    import json
    assert json.load(open(P.PROP_CONFIG)).get("session_window_ist") is None
