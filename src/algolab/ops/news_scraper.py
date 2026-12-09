"""News scraper (plan 6.8): the economic calendar, fetched once a day from the ops path only.

Off unless news.scraper_enabled is true. The framework never calls the network: it reads the cache this module
writes (windows_for_gate). A failed or stale fetch falls back to the manual blackout list and raises an alert.
Times from the source are read in news.source_tz and stored in UTC.

Login is used only when the stored session is missing or rejected. Credentials come from environment
variables named in news.login (the encrypted .env values are loaded into the environment at startup).
Secrets and cookies are never logged.

The HTML parser matches the calendar's markup by class name. Check it once against the live page before
enabling the scraper: the markup of a third-party site can change without notice.
"""
from __future__ import annotations

import html as htmllib
import http.cookiejar
import logging
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from typing import Callable
from zoneinfo import ZoneInfo

import pandas as pd

from algolab.framework.prop import IST_OFFSET, NewsRules, utc_naive
from algolab.ops import alerts
from algolab.ops.state import now_utc, read_json, write_json

log = logging.getLogger("algolab.news")
NEWS_STATE = "news_cache.json"
SESSION_STATE = "news_session.json"
USER_AGENT = "Mozilla/5.0 (algolab news reader; contact the owner before changing)"


class NewsError(RuntimeError):
    pass


# ---------- parsing ----------

_ROW = re.compile(r'<tr\b[^>]*class="([^"]*calendar__row[^"]*)"[^>]*>(.*?)</tr>', re.S | re.I)
_TAG = re.compile(r"<[^>]+>")
_TIME = re.compile(r"^(\d{1,2}):(\d{2})\s*([ap]m)$", re.I)


def _text(fragment: str) -> str:
    return re.sub(r"\s+", " ", htmllib.unescape(_TAG.sub(" ", fragment))).strip()


def _cell(row: str, css: str) -> str:
    m = re.search(rf'<td\b[^>]*class="[^"]*{css}[^"]*"[^>]*>(.*?)</td>', row, re.S | re.I)
    return _text(m.group(1)) if m else ""


def parse_calendar(page: str, source_tz: str, year: int) -> list[dict]:
    """High-impact events as {"time_utc", "currency", "impact", "title"}. Rows without a usable time (all day,
    tentative) are skipped. The day header sets the date of the rows that follow it."""
    tz = ZoneInfo(source_tz)
    day = None
    events: list[dict] = []
    for cls, body in _ROW.findall(page):
        if "calendar__row--day" in cls:
            day = _parse_day(_text(body), year)
            continue
        if day is None:
            continue
        if "icon--ff-impact-red" not in body:            # high impact only
            continue
        when = _parse_time(_cell(body, "calendar__time"))
        currency = _cell(body, "calendar__currency")
        title = _cell(body, "calendar__event-title")
        if when is None or not currency:
            continue
        local = datetime.combine(day, when, tzinfo=tz)
        events.append({"time_utc": local.astimezone(timezone.utc).replace(tzinfo=None).isoformat(),
                       "currency": currency.upper(), "impact": "high", "title": title[:120]})
    return events


def _parse_day(text: str, year: int):
    m = re.search(r"([A-Za-z]{3})\s+(\d{1,2})", text)
    if not m:
        return None
    return datetime.strptime(f"{m.group(1)} {m.group(2)} {year}", "%b %d %Y").date()


def _parse_time(text: str):
    m = _TIME.match(text.replace(" ", ""))
    if not m:
        return None
    hour, minute, ampm = int(m.group(1)), int(m.group(2)), m.group(3).lower()
    hour = hour % 12 + (12 if ampm == "pm" else 0)
    return datetime.strptime(f"{hour:02d}:{minute:02d}", "%H:%M").time()


# ---------- fetching ----------

def _open(cookie: str | None, jar: http.cookiejar.CookieJar | None = None):
    jar = jar if jar is not None else http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    return opener, jar


def _get(url: str, cookie: str | None, timeout: float = 20.0) -> tuple[int, str, str]:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Cookie": cookie or ""})
    opener, _ = _open(cookie)
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.status, resp.geturl(), resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, url, ""


def _login(rules: NewsRules, sleep: Callable[[float], None]) -> str:
    """Post the login form with the credentials from the environment. Returns a Cookie header value."""
    cfg = rules.login or {}
    user = os.environ.get(cfg.get("user_env", ""), "")
    password = os.environ.get(cfg.get("password_env", ""), "")
    if not user or not password:
        raise NewsError("login credentials are not set in the environment")
    sleep(rules.request_gap_seconds)
    body = urllib.parse.urlencode({cfg["user_field"]: user, cfg["password_field"]: password}).encode()
    jar = http.cookiejar.CookieJar()
    opener, _ = _open(None, jar)
    req = urllib.request.Request(cfg["url"], data=body, headers={"User-Agent": USER_AGENT})
    try:
        with opener.open(req, timeout=20.0) as resp:
            resp.read()
    except urllib.error.HTTPError as e:
        raise NewsError(f"login refused (HTTP {e.code})") from None
    cookies = "; ".join(f"{c.name}={c.value}" for c in jar)
    if not cookies:
        raise NewsError("login returned no session cookie")
    write_json(SESSION_STATE, {"cookie": cookies, "saved_at": now_utc().isoformat()})
    return cookies


def fetch_calendar(rules: NewsRules, sleep: Callable[[float], None] = time.sleep) -> str:
    """The calendar page. The request gap is enforced between requests; login only when needed."""
    session = read_json(SESSION_STATE, None)
    cookie = session.get("cookie") if isinstance(session, dict) else None
    status, final_url, page = _get(rules.source_url, cookie)
    rejected = status in (401, 403) or (rules.login and "login" in urllib.parse.urlparse(final_url).path.lower())
    if rejected and rules.login:
        sleep(rules.request_gap_seconds)
        cookie = _login(rules, sleep)
        sleep(rules.request_gap_seconds)
        status, final_url, page = _get(rules.source_url, cookie)
    if status != 200 or not page:
        raise NewsError(f"calendar fetch failed (HTTP {status})")
    return page


# ---------- fallback feed (weekly XML, times in UTC) ----------

def parse_feed(xml_bytes: bytes, impact: str = "High") -> list[dict]:
    """High-impact events from the weekly XML feed, as the same dicts parse_calendar returns. Feed dates are
    MM-DD-YYYY and times are UTC. Rows without a usable time (all day, tentative) are skipped."""
    root = ET.fromstring(xml_bytes)
    if root.tag != "weeklyevents":
        raise NewsError("fallback feed is not a weekly calendar")
    events: list[dict] = []
    for ev in root.iter("event"):
        if (ev.findtext("impact") or "").strip().lower() != impact.lower():
            continue
        try:
            day = datetime.strptime((ev.findtext("date") or "").strip(), "%m-%d-%Y").date()
        except ValueError:
            continue
        when = _parse_time((ev.findtext("time") or "").strip())
        currency = (ev.findtext("country") or "").strip().upper()
        if when is None or not currency:
            continue
        utc = datetime.combine(day, when, tzinfo=timezone.utc)
        events.append({"time_utc": utc.replace(tzinfo=None).isoformat(), "currency": currency,
                       "impact": "high", "title": (ev.findtext("title") or "").strip()[:120]})
    return events


def fetch_feed(rules: NewsRules, sleep: Callable[[float], None] = time.sleep) -> bytes:
    """The weekly XML feed (no login). Returns the raw bytes; parse_feed reads them."""
    req = urllib.request.Request(rules.fallback_url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=20.0) as resp:
            return resp.read()
    except urllib.error.HTTPError as e:
        raise NewsError(f"fallback feed fetch failed (HTTP {e.code})") from None


def _week_key(ist: datetime) -> str:
    year, week, _ = ist.isocalendar()
    return f"{year}-W{week:02d}"


# ---------- weekly run (ops path) ----------

def refresh(rules: NewsRules, *, now: datetime | None = None, fetch=fetch_calendar, feed=fetch_feed,
            sleep: Callable[[float], None] = time.sleep) -> dict | None:
    """Fetch once per ISO week, after fetch_time_ist (IST). The calendar page is tried first; if it fails, the weekly
    XML feed is used. One attempt per day after a failure. Returns the new cache on success, else None. A failure
    alerts and leaves the manual list in charge."""
    if not rules.scraper_enabled:
        return None
    now = now or now_utc()
    ist = utc_naive(now) + IST_OFFSET
    fetch_h, fetch_m = (int(x) for x in rules.fetch_time_ist.split(":"))
    if (ist.hour, ist.minute) < (fetch_h, fetch_m):
        return None
    today, week = ist.date().isoformat(), _week_key(ist)
    cache = read_json(NEWS_STATE, None) or {}
    if cache.get("week") == week and cache.get("fetched_at"):
        return None
    if cache.get("attempt_for") == today:
        return None
    cache["attempt_for"] = today
    try:
        try:
            events = parse_calendar(fetch(rules, sleep), rules.source_tz, ist.year)
            source = rules.source_url
        except Exception as page_err:
            if not rules.fallback_url:
                raise
            log.warning("news calendar page failed (%s); using the weekly feed", type(page_err).__name__)
            sleep(rules.request_gap_seconds)
            events = parse_feed(feed(rules, sleep), rules.fallback_impact)
            source = rules.fallback_url
    except Exception as e:                              # any failure: alert, keep the manual list in charge
        log.error("news scraper failed: %s", type(e).__name__)
        alerts.send(f"News scraper failed ({type(e).__name__}: {e}). Using the manual blackout list until the next "
                    f"good fetch.", "WARNING", key="news-scraper-failed", cooldown_min=600)
        write_json(NEWS_STATE, cache)
        return None
    cache.update(fetched_at=utc_naive(now).isoformat(), week=week, events=events, source=source)
    write_json(NEWS_STATE, cache)
    log.info("news calendar: %d high-impact events from %s", len(events), source)
    return cache


def windows_for_gate(rules: NewsRules | None, now=None) -> tuple[list[tuple[pd.Timestamp, pd.Timestamp]], str]:
    """Blackout windows from the cached calendar, for the framework gate. No network. Returns (windows, status):
    status "off" (scraper disabled), "none" (no data yet) or "stale" (older than stale_after_hours), or "ok"."""
    if rules is None or not rules.scraper_enabled:
        return [], "off"
    cache = read_json(NEWS_STATE, None) or {}
    if not cache.get("fetched_at"):
        return [], "none"
    now = utc_naive(now or now_utc())
    fetched = pd.Timestamp(cache["fetched_at"])
    if now - fetched > pd.Timedelta(hours=rules.stale_after_hours):
        return [], "stale"
    before, after = pd.Timedelta(minutes=rules.blackout_before_min), pd.Timedelta(minutes=rules.blackout_after_min)
    windows = []
    for ev in cache.get("events", []):
        if ev.get("currency") not in rules.currencies:
            continue
        t = pd.Timestamp(ev["time_utc"])
        windows.append((t - before, t + after))
    return windows, "ok"


def check_status(rules: NewsRules | None, now=None) -> None:
    """Ops-path alerts (once per cooldown): scraper stale or missing while enabled."""
    _, status = windows_for_gate(rules, now)
    if status in ("stale", "none"):
        alerts.send(f"News calendar {status}: the scraper is enabled but has no fresh data. The manual blackout list "
                    f"is in use.", "WARNING", key="news-stale", cooldown_min=720)


def manual_list_check(rules: NewsRules | None) -> None:
    """Plan 6.8: with the scraper off and no manual windows, say so once a day."""
    if rules is None or rules.scraper_enabled or rules.blackout:
        return
    alerts.send("News rule inactive: no blackout events (scraper off, manual list empty).", "WARNING",
                key="news-inactive", cooldown_min=1440)
