"""Monitor panels for the FastAPI dashboard: halts, stale validation, open positions, risk, equity, validate job.
Each test runs on the isolated state folder from conftest and a temporary config tree."""
import json
import sys

import pytest

from algolab.dashboard import panels
from algolab.ops import journal
from algolab.ops import news_scraper as NS
from algolab.ops import state as st


def _write(p, obj):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj), encoding="utf-8")


@pytest.fixture
def root(tmp_path):
    _write(tmp_path / "config" / "ops.json", {"risk": {"max_daily_loss": 0.03, "max_drawdown_kill": 0.15}})
    _write(tmp_path / "config" / "llm.json", {"daily_token_budget": 1000})
    return tmp_path


# ---------- status and halts ----------

def test_status_lists_every_reason_trading_is_stopped(root):
    st.engage_kill("drawdown breached")
    s = panels.status(root)
    assert s["trading_enabled"] is False and s["kill"] is True
    assert s["kill_reason"] == "drawdown breached"
    assert s["can_trade"] is False
    assert any("kill switch on: drawdown breached" in h for h in s["halts"])
    assert "validation not_run" in s["halts"]


def test_status_with_no_halts_when_validated_and_no_kill(root, monkeypatch):
    from algolab.backtest import validate as v
    from algolab.ops import automation
    monkeypatch.setattr(v, "config_fingerprint", lambda: "abc")
    _write(root / "reports" / "validation.json", {"passed": True, "reasons": [], "fingerprint": "abc"})
    _write(root / "config" / "framework.json", {"enabled": True})
    automation.set_enabled(True, "test")                  # can_trade needs automation and the framework on (D5)
    s = panels.status(root)
    assert s["halts"] == [] and s["trading_enabled"] is True and s["validation"]["state"] == "passed"
    assert s["can_trade"] is True


def test_stale_validation_blocks_and_says_why(root, monkeypatch):
    from algolab.backtest import validate as v
    monkeypatch.setattr(v, "config_fingerprint", lambda: "new")
    _write(root / "reports" / "validation.json", {"passed": True, "reasons": [], "fingerprint": "old"})
    val = panels.validation(root)
    assert val["state"] == "stale" and val["passed"] is False
    assert "settings changed" in val["reasons"][0]


def test_failed_validation_is_not_passed(root, monkeypatch):
    from algolab.backtest import validate as v
    monkeypatch.setattr(v, "config_fingerprint", lambda: "abc")
    _write(root / "reports" / "validation.json",
           {"passed": False, "reasons": ["profit factor 0.9 below 1.2"], "fingerprint": "abc"})
    assert panels.validation(root)["state"] == "failed"


def test_framework_block_and_cycle_error_are_halts(root):
    st.write_json("framework_last_cycle.json", {"ts": "t", "may_trade": False, "reason": "max open trades reached"})
    assert "max open trades reached" in panels.status(root)["halts"]
    st.write_json("framework_last_cycle.json", {"ts": "t", "error": "MT5 contract failed"})
    assert any("MT5 contract failed" in h for h in panels.status(root)["halts"])


# ---------- trades and open positions ----------

def test_open_positions_are_opens_without_a_close(root):
    journal.record_open(source="framework", strategy="scalp", symbol="EURUSD", side="BUY", ticket=1,
                        lots=0.1, entry=1.10, sl=1.09, tp=1.12)
    journal.record_open(source="framework", strategy="scalp", symbol="GBPUSD", side="SELL", ticket=2,
                        lots=0.1, entry=1.30, sl=1.31, tp=None)
    journal.record_close({"strategy": "scalp", "symbol": "GBPUSD", "reason": "TP", "price": 1.29,
                          "ticket": 2, "pnl": 12.5})
    opens = panels.open_positions()
    assert [p["ticket"] for p in opens] == [1]


def test_open_without_ticket_is_not_shown_as_open(root):
    journal.record_open(source="legacy", strategy="engulfing", symbol="EURUSD", side="BUY", ticket=None,
                        lots=0.1, entry=1.1, sl=1.09, tp=None)
    assert panels.open_positions() == []


def test_unknown_pnl_is_shown_as_unknown_not_zero(root):
    journal.record_open(source="framework", strategy="scalp", symbol="EURUSD", side="BUY", ticket=7,
                        lots=0.1, entry=1.1, sl=1.09, tp=None)
    journal.record_close({"strategy": "scalp", "symbol": "EURUSD", "reason": "SL", "price": 1.09,
                          "ticket": 7, "pnl": None})
    row = panels.trades()[0]
    assert row["kind"] == "close" and row["pnl"] == "unknown"


# ---------- risk ----------

def test_risk_ratios_and_status(root):
    st.write_json("risk.json", {"peak": 10000.0, "day": panels._today(), "day_start": 10000.0})
    st.write_json("framework_last_cycle.json", {"ts": "t", "equity": 9750.0, "net_deposits": 0.0})   # 2.5% down today
    r = panels.risk(root)
    daily = next(i for i in r["items"] if i["name"] == "Daily loss (ops)")
    assert daily["used_pct"] == 2.5 and daily["limit_pct"] == 3.0
    assert daily["status"] == "warn"                                             # 83% of the limit
    dd = next(i for i in r["items"] if i["name"].startswith("Drawdown"))
    assert dd["used_pct"] == 2.5 and dd["status"] == "ok"


def test_risk_breach_at_the_limit(root):
    st.write_json("risk.json", {"peak": 10000.0, "day": panels._today(), "day_start": 10000.0})
    st.write_json("framework_last_cycle.json", {"ts": "t", "equity": 9700.0, "net_deposits": 0.0})   # exactly 3% down
    daily = next(i for i in panels.risk(root)["items"] if i["name"] == "Daily loss (ops)")
    assert daily["status"] == "breach"


def test_risk_with_no_cycle_says_so(root):
    r = panels.risk(root)
    assert r["equity"] is None and r["items"] == [] and r["note"] == "no cycle has run yet"
    assert r["mode"] in ("prop", "personal")


def test_news_panel_is_off_without_a_news_block(root):
    assert panels.news(root) == {"status": "off", "events": []}


def test_short_names_are_for_display_only():
    assert panels.SHORT_NAMES["seq_ocl_sell_fail_bottom"] == "OCL sell bottom"
    rows = panels.strategies([])
    assert all("short" in r and "name" in r for r in rows)


# ---------- equity history ----------

def test_equity_history_skips_torn_lines(root):
    st.append_equity(10000.0)
    st.append_equity(10050.5)
    path = st.STATE_DIR / "equity_history.jsonl"
    path.write_text(path.read_text() + "{not json\n", encoding="utf-8")
    rows = panels.equity()
    assert [r["equity"] for r in rows] == [10000.0, 10050.5]


def test_equity_history_empty_when_missing(root):
    assert panels.equity() == []


# ---------- autotune and tokens ----------

def test_tokens_reset_on_a_new_day(root):
    st.write_json("tokens.json", {"day": "1999-01-01", "used": 900, "calls": 5, "cache": {"a": 1}})
    t = panels.tokens(root)
    assert t["used"] == 0 and t["calls"] == 0 and t["limit"] == 1000


def test_tokens_today(root):
    st.write_json("tokens.json", {"day": panels._today(), "used": 250, "calls": 3, "cache": {"a": 1, "b": 2}})
    t = panels.tokens(root)
    assert t["used"] == 250 and t["ratio"] == 0.25 and t["cached"] == 2


# ---------- validate job ----------

def test_validate_job_runs_and_records_success(root):
    job = panels.start_validate(root, background=False,
                                command=[sys.executable, "-c", "print('passed')"])
    assert job["state"] == "done" and job["returncode"] == 0 and "passed" in job["tail"]


def test_validate_job_records_failure(root):
    job = panels.start_validate(root, background=False,
                                command=[sys.executable, "-c", "import sys; print('no data'); sys.exit(2)"])
    assert job["state"] == "failed" and job["returncode"] == 2


def test_validate_job_refuses_a_second_run_while_one_is_running(root):
    st.write_json(panels.JOB_FILE, {"state": "running", "started": panels._now()})
    with pytest.raises(panels.JobBusy):
        panels.start_validate(root, background=False, command=[sys.executable, "-c", "pass"])


def test_validate_job_running_too_long_is_treated_as_left_behind(root):
    old = "2000-01-01T00:00:00+00:00"
    st.write_json(panels.JOB_FILE, {"state": "running", "started": old})
    job = panels.start_validate(root, background=False, command=[sys.executable, "-c", "print('ok')"])
    assert job["state"] == "done"


def test_validate_job_idle_by_default(root):
    assert panels.validate_job() == {"state": "idle"}


# ---------- scanner log and news for the traded symbols ----------

def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


def test_scanner_log_keeps_only_fresh_entries_with_a_symbol(tmp_path):
    from datetime import datetime, timedelta, timezone
    now = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
    fresh = (now - timedelta(minutes=5)).isoformat()
    old = (now - timedelta(hours=3)).isoformat()
    _write(tmp_path / "reports" / "cycle_a.json", {"ts": fresh, "take": [
        {"symbol": "EURUSD", "side": "BUY", "time": "t1"}, {"side": "BUY"}]})
    _write(tmp_path / "reports" / "cycle_b.json", {"ts": old, "take": [{"symbol": "GBPUSD", "side": "SELL"}]})
    rows = panels.signals(root=tmp_path, now=now)
    assert [r["symbol"] for r in rows] == ["EURUSD"]


def test_news_shows_next_two_events_for_the_traded_currencies_in_ist(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    from algolab.dashboard import trade_setup
    monkeypatch.setattr(trade_setup, "read_setup", lambda root=None: {"symbols": ["EURUSD"]})
    _write(tmp_path / "config" / "prop.json", {"news": {"scraper_enabled": True, "fetch_time_ist": "03:00",
                                                       "stale_after_hours": 192, "request_gap_seconds": 5,
                                                       "currencies": ["USD", "EUR", "GBP", "JPY"]}})
    st.write_json(NS.NEWS_STATE, {"fetched_at": "2026-12-09T06:00:00", "events": [
        {"time_utc": "2026-12-10T13:30:00", "currency": "USD", "title": "CPI m/m", "impact": "high"},
        {"time_utc": "2026-12-09T19:00:00", "currency": "USD", "title": "FOMC Statement", "impact": "high"},
        {"time_utc": "2026-12-11T07:00:00", "currency": "GBP", "title": "GDP m/m", "impact": "high"},
        {"time_utc": "2026-12-10T08:30:00", "currency": "CHF", "title": "SNB Policy", "impact": "high"},
    ]})
    now = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
    n = panels.news(root=tmp_path, now=now)
    assert [e["title"] for e in n["events"]] == ["FOMC Statement", "CPI m/m"]   # GBP and CHF filtered out
    assert n["events"][0]["time_ist"] == "Dec 10 00:30 IST"                    # 19:00 UTC +05:30
