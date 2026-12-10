"""Plan 6.8: news scraper. No network: fetch is injected or stubbed. Tests use a temporary state dir."""
from datetime import datetime, timezone

import pandas as pd
import pytest

from algolab.framework import prop as PR
from algolab.ops import alerts
from algolab.ops import news_scraper as NS
from algolab.ops import state as S

PAGE = """
<table>
<tr class="calendar__row calendar__row--day"><td>Mon Dec 7</td></tr>
<tr class="calendar__row" data-event-id="1">
  <td class="calendar__time">2:30pm</td>
  <td class="calendar__currency">USD</td>
  <td class="calendar__impact"><span class="icon icon--ff-impact-red"></span></td>
  <td class="calendar__event-title">Non-Farm Payrolls</td></tr>
<tr class="calendar__row" data-event-id="2">
  <td class="calendar__time">3:00pm</td>
  <td class="calendar__currency">USD</td>
  <td class="calendar__impact"><span class="icon icon--ff-impact-orange"></span></td>
  <td class="calendar__event-title">Medium event</td></tr>
<tr class="calendar__row" data-event-id="3">
  <td class="calendar__time">All Day</td>
  <td class="calendar__currency">EUR</td>
  <td class="calendar__impact"><span class="icon icon--ff-impact-red"></span></td>
  <td class="calendar__event-title">Holiday</td></tr>
</table>
"""


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "STATE_DIR", tmp_path)
    sent = []
    monkeypatch.setattr(alerts, "send", lambda text, level="INFO", **kw: sent.append((level, text, kw.get("key"))))
    return sent


def rules(**kw):
    base = dict(scraper_enabled=True, fetch_time_ist="03:00", stale_after_hours=24, request_gap_seconds=5,
                source_tz="America/New_York")
    base.update(kw)
    return PR.NewsRules.from_dict(base)


# ---- parsing ----

def test_parser_keeps_only_high_impact_timed_events_in_utc():
    events = NS.parse_calendar(PAGE, "America/New_York", 2026)
    assert len(events) == 1
    ev = events[0]
    assert ev["currency"] == "USD" and ev["title"] == "Non-Farm Payrolls"
    # 2:30pm New York in December (EST, UTC-5) is 19:30 UTC
    assert ev["time_utc"] == "2026-12-07T19:30:00"


# ---- once a day, ops path ----

def test_refresh_waits_for_the_fetch_time_then_fetches_once(state):
    calls = []
    fetch = lambda r, sleep: (calls.append(1), PAGE)[1]
    before = datetime(2026, 12, 6, 20, 0, tzinfo=timezone.utc)      # 01:30 IST: too early
    assert NS.refresh(rules(), now=before, fetch=fetch) is None and calls == []
    after = datetime(2026, 12, 6, 22, 0, tzinfo=timezone.utc)       # 03:30 IST
    cache = NS.refresh(rules(), now=after, fetch=fetch, sleep=lambda s: None)
    assert cache and len(cache["events"]) == 1 and calls == [1]
    assert NS.refresh(rules(), now=after, fetch=fetch, sleep=lambda s: None) is None
    assert calls == [1]                                              # not fetched again the same day


def test_a_failed_fetch_alerts_once_and_is_not_retried_that_day(state):
    def boom(r, sleep):
        raise NS.NewsError("HTTP 500")
    now = datetime(2026, 12, 6, 22, 0, tzinfo=timezone.utc)
    assert NS.refresh(rules(), now=now, fetch=boom, sleep=lambda s: None) is None
    assert any(level == "WARNING" and "failed" in text for level, text, _ in state)
    calls = []
    NS.refresh(rules(), now=now, fetch=lambda r, s: calls.append(1) or PAGE, sleep=lambda s: None)
    assert calls == []


def test_disabled_scraper_never_fetches(state):
    calls = []
    assert NS.refresh(rules(scraper_enabled=False), now=datetime(2026, 12, 6, 22, tzinfo=timezone.utc),
                      fetch=lambda r, s: calls.append(1)) is None
    assert calls == []


# ---- request gap and login ----

def test_the_request_gap_is_enforced_before_a_login(monkeypatch, state):
    gaps = []
    monkeypatch.setattr(NS, "_get", lambda url, cookie, timeout=20.0: (403, url, ""))
    monkeypatch.setattr(NS, "_login", lambda r, sleep: "sid=abc")
    monkeypatch.setattr(NS, "read_json", lambda name, default=None, strict=False: default)
    r = rules(login={"url": "https://x/login", "user_env": "U", "password_env": "P",
                     "user_field": "u", "password_field": "p"})
    with pytest.raises(NS.NewsError):
        NS.fetch_calendar(r, sleep=gaps.append)          # second GET still 403: refused, not retried forever
    assert gaps and all(g >= 5 for g in gaps)


def test_login_only_when_the_session_is_rejected(monkeypatch, state):
    logins = []
    monkeypatch.setattr(NS, "_get", lambda url, cookie, timeout=20.0: (200, url, PAGE))
    monkeypatch.setattr(NS, "_login", lambda r, sleep: logins.append(1) or "sid=abc")
    monkeypatch.setattr(NS, "read_json", lambda name, default=None, strict=False: default)
    r = rules(login={"url": "https://x/login", "user_env": "U", "password_env": "P",
                     "user_field": "u", "password_field": "p"})
    assert NS.fetch_calendar(r, sleep=lambda s: None) == PAGE
    assert logins == []


# ---- staleness and windows ----

def test_stale_data_counts_as_a_failure_and_gives_no_windows(state):
    NS.write_json(NS.NEWS_STATE, {"fetched_at": "2026-12-05T00:00:00", "events": [
        {"time_utc": "2026-12-06T10:00:00", "currency": "USD", "impact": "high", "title": "x"}]})
    now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)          # 36 h after the fetch
    assert NS.windows_for_gate(rules(), now) == ([], "stale")


def test_fresh_data_gives_windows_around_the_events_of_the_watched_currencies(state):
    NS.write_json(NS.NEWS_STATE, {"fetched_at": "2026-12-06T00:00:00", "events": [
        {"time_utc": "2026-12-06T10:00:00", "currency": "USD", "impact": "high", "title": "x"},
        {"time_utc": "2026-12-06T11:00:00", "currency": "NZD", "impact": "high", "title": "not watched"}]})
    windows, status = NS.windows_for_gate(rules(), datetime(2026, 12, 6, 9, 0, tzinfo=timezone.utc))
    assert status == "ok"
    assert windows == [(pd.Timestamp("2026-12-06T09:45"), pd.Timestamp("2026-12-06T10:15"))]


def test_scraper_off_gives_no_windows():
    assert NS.windows_for_gate(rules(scraper_enabled=False)) == ([], "off")


# ---- the guard uses the windows; the scraper alone never places or skips an entry ----

def guard(**news):
    cfg = PR.load_prop_config()
    cfg = {**cfg, "allowed_instruments": ["XAUUSD", "EURUSD"], "drawdown_type": "static",
           "max_drawdown_pct": 10.0, "drawdown_basis": "equity", "news": {**cfg["news"], **news}}
    return PR.guard_from_config(cfg, None)


def test_an_entry_inside_a_scraper_window_is_refused_by_the_news_rule():
    g = guard()
    g.update("2026-12-07 14:00", 10000)
    window = [(pd.Timestamp("2026-12-07T13:45"), pd.Timestamp("2026-12-07T14:15"))]
    ok, why = g.check_entry("2026-12-07 14:00", 10000, 0, 0.0, symbol="EURUSD", news_windows=window)
    assert not ok and "news blackout" in why


def test_stale_scraper_data_does_not_block_an_entry_by_itself(state):
    NS.write_json(NS.NEWS_STATE, {"fetched_at": "2026-12-05T00:00:00", "events": [
        {"time_utc": "2026-12-07T14:00:00", "currency": "USD", "impact": "high", "title": "x"}]})
    g = guard()
    g.update("2026-12-07 13:00", 10000)
    windows, status = NS.windows_for_gate(rules(), datetime(2026, 12, 7, 13, 0, tzinfo=timezone.utc))
    assert status == "stale" and windows == []                       # 36 h old: a failure, no scraper windows
    ok, why = g.check_entry("2026-12-07 13:00", 10000, 0, 0.0, symbol="EURUSD", news_windows=windows)
    assert ok, why                                                    # the manual list (empty) is what applies


def test_the_manual_list_is_checked_even_when_the_scraper_is_off():
    g = guard(blackout=[{"start": "2026-12-07T13:00:00", "end": "2026-12-07T15:00:00", "name": "FOMC"}])
    g.update("2026-12-07 14:00", 10000)
    ok, why = g.check_entry("2026-12-07 14:00", 10000, 0, 0.0, symbol="EURUSD")
    assert not ok and "news blackout" in why


def test_manual_list_alert_when_empty_and_scraper_off(state):
    NS.manual_list_check(rules(scraper_enabled=False))
    assert any("News rule inactive" in text for _, text, _ in state)
