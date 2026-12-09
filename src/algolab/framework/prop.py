"""Funded-account rules (plan 6.7): one flat config, config/prop.json, in the schema of plan section 4.

Every entry is checked in the order of plan 6.7, and each refusal names its rule. Limits are measured on
EQUITY, which includes floating P/L (the stricter reading).

Status: ACTIVE -> FAILED (a total or daily loss limit was breached) or ACTIVE -> PASSED (challenge phase only:
profit target reached and the minimum trading days met). FAILED is sticky: only a person clears it, with
`python -m algolab.framework.prop reset --confirm`.

Missing or null required fields (or an unusable value) switch trading off for entries ("prop_incomplete").
Exits and the weekend flatten keep running. Nothing here talks to the broker.

Known limits:
  - Equity is observed once per framework cycle (5 minutes live). A breach between observations is seen at the
    next observation. Keep the 8 % buffer above zero.
  - The daily loss base is the equity at the 03:00 IST reset. The worst-case rule uses planned stop risk.
"""
from __future__ import annotations

import argparse
import json
import logging
import re
from dataclasses import asdict, dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any, Iterable

import pandas as pd

from algolab.profile import ROOT

log = logging.getLogger("algolab.prop")
ACTIVE, PASSED, FAILED = "ACTIVE", "PASSED", "FAILED"
PROP_CONFIG = ROOT / "config" / "prop.json"
PROP_STATE = "prop_state.json"
IST_OFFSET = timedelta(hours=5, minutes=30)           # India has no DST: a fixed offset

REQUIRED = ("firm", "phase", "account_size_usd", "max_daily_loss_pct", "daily_reset_ist", "profit_target_pct",
            "min_trading_days", "consistency_limit_pct", "weekend_hold_allowed", "automation_allowed", "news")
OPTIONAL = ("drawdown_type", "max_drawdown_pct", "drawdown_basis", "allowed_instruments", "max_lots_total",
            "max_positions", "session_window_ist")
# Keys the plan states only in prose (8 % buffer, 0.4 % per order, Friday cut-off). Kept in the file, not in code.
ADDED = ("weekend_close_utc", "buffer_of_daily_room_pct", "per_order_max_pct", "firm_name")
NEWS_REQUIRED = ("scraper_enabled", "fetch_time_ist", "stale_after_hours", "request_gap_seconds")
NEWS_OPTIONAL = ("blackout", "blackout_before_min", "blackout_after_min", "currencies",
                 "source_url", "source_tz", "login", "fallback_url", "fallback_impact")
TOP_LEVEL = ("enabled",) + REQUIRED + OPTIONAL + ADDED

_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


# MT5 SYMBOL_TRADE_MODE_FULL. The other modes (disabled, long-only, short-only, close-only) block a new entry.
SYMBOL_TRADE_MODE_FULL = 4


def session_open(spec: dict | None) -> tuple[bool, str]:
    """Plan 6.7 rule 4, session part (fail closed). The MT5 Python API gives the symbol's trade mode but not its
    session times, so an open session is taken as full trading mode on the symbol. Any other mode, or an unknown
    spec, blocks the entry. The weekend window is checked separately (weekend_blocked)."""
    if not spec or spec.get("trade_mode") is None:
        return False, "session: symbol trade mode unknown (fail closed)"
    mode = int(spec["trade_mode"])
    if mode != SYMBOL_TRADE_MODE_FULL:
        return False, f"session: symbol trade mode {mode} is not full trading (session closed or restricted)"
    return True, "ok"


class PropError(RuntimeError):
    pass


def utc_naive(ts) -> pd.Timestamp:
    t = pd.Timestamp(ts)
    if t.tzinfo is not None:
        t = t.tz_convert("UTC").tz_localize(None)
    return t


def _hhmm(value: Any, name: str) -> tuple[int, int]:
    if not isinstance(value, str) or not _HHMM.match(value):
        raise PropError(f"{name} must be HH:MM, got {value!r}")
    h, m = value.split(":")
    return int(h), int(m)


def _window(raw: Any) -> tuple | None:
    """session_window_ist: null (no window) or {"start": "HH:MM", "end": "HH:MM"} in IST. A start after the end
    means the window runs past midnight."""
    if raw is None:
        return None
    if not isinstance(raw, dict) or set(raw) != {"start", "end"}:
        raise PropError("session_window_ist must be null or {\"start\": \"HH:MM\", \"end\": \"HH:MM\"}")
    return (str(raw["start"]), str(raw["end"]))


def _ist_to_utc(hhmm: str) -> timedelta:
    h, m = _hhmm(hhmm, "daily_reset_ist")
    return (timedelta(hours=h, minutes=m) - IST_OFFSET) % timedelta(days=1)


@dataclass(frozen=True)
class NewsRules:
    scraper_enabled: bool
    fetch_time_ist: str
    stale_after_hours: float
    request_gap_seconds: float
    blackout: tuple = ()                    # manual windows: {"start", "end", "name"} (UTC)
    blackout_before_min: float = 15.0
    blackout_after_min: float = 15.0
    currencies: tuple = ("USD", "EUR", "GBP", "JPY")
    source_url: str = "https://www.forexfactory.com/calendar"
    source_tz: str = "UTC"                  # the timezone the source shows its times in
    login: dict | None = None               # {"url", "user_env", "password_env", "user_field", "password_field"}
    fallback_url: str | None = None         # weekly XML feed used when the calendar page fails (UTC times)
    fallback_impact: str = "High"           # impact level kept from the fallback feed

    def __post_init__(self) -> None:
        _hhmm(self.fetch_time_ist, "news.fetch_time_ist")
        if self.stale_after_hours <= 0:
            raise PropError("news.stale_after_hours must be > 0")
        if self.request_gap_seconds < 5:
            raise PropError("news.request_gap_seconds must be >= 5 (plan 6.8)")
        if self.fallback_url is not None and not str(self.fallback_url).startswith("https://"):
            raise PropError("news.fallback_url must be an https URL")
        if self.blackout_before_min < 0 or self.blackout_after_min < 0:
            raise PropError("news blackout minutes must be >= 0")
        for item in self.blackout:
            s, e = utc_naive(item["start"]), utc_naive(item["end"])
            if e <= s:
                raise PropError(f"news blackout {item.get('name', '?')}: end must be after start")

    @classmethod
    def from_dict(cls, d: Any) -> "NewsRules":
        if not isinstance(d, dict):
            raise PropError("news must be an object")
        unknown = set(d) - set(NEWS_REQUIRED) - set(NEWS_OPTIONAL)
        if unknown:
            raise PropError(f"unknown news field(s): {sorted(unknown)}")
        missing = [k for k in NEWS_REQUIRED if d.get(k) is None]
        if missing:
            raise PropError(f"news field(s) missing or null: {missing}")
        blackout = tuple(d.get("blackout") or ())
        for item in blackout:
            if not isinstance(item, dict) or "start" not in item or "end" not in item:
                raise PropError("news.blackout items need start and end")
        return cls(scraper_enabled=bool(d["scraper_enabled"]), fetch_time_ist=d["fetch_time_ist"],
                   stale_after_hours=float(d["stale_after_hours"]),
                   request_gap_seconds=float(d["request_gap_seconds"]), blackout=blackout,
                   blackout_before_min=float(d.get("blackout_before_min", 15.0)),
                   blackout_after_min=float(d.get("blackout_after_min", 15.0)),
                   currencies=tuple(d.get("currencies", ("USD", "EUR", "GBP", "JPY"))),
                   source_url=d.get("source_url", "https://www.forexfactory.com/calendar"),
                   source_tz=d.get("source_tz", "UTC"), login=d.get("login"),
                   fallback_url=d.get("fallback_url"), fallback_impact=d.get("fallback_impact", "High"))


@dataclass(frozen=True)
class PropRules:
    firm: str
    phase: str
    account_size_usd: float
    max_daily_loss_pct: float
    daily_reset_ist: str
    profit_target_pct: float
    min_trading_days: int
    consistency_limit_pct: float
    weekend_hold_allowed: bool
    automation_allowed: bool
    news: NewsRules
    drawdown_type: str | None = None
    max_drawdown_pct: float | None = None
    drawdown_basis: str | None = None
    allowed_instruments: tuple | None = None
    max_lots_total: float | None = None
    max_positions: int | None = None
    weekend_close_utc: str = "20:00"
    firm_name: str | None = None          # reference label only: shown on the dashboard, used by no rule
    buffer_of_daily_room_pct: float = 8.0
    per_order_max_pct: float = 0.4
    session_window_ist: tuple | None = None     # (start, end) "HH:MM" IST: no new entries outside it

    def __post_init__(self) -> None:
        if self.phase not in ("funded", "challenge"):
            raise PropError("phase must be 'funded' or 'challenge'")
        if self.account_size_usd <= 0:
            raise PropError("account_size_usd must be > 0")
        if not 0 < self.max_daily_loss_pct <= 100:
            raise PropError("max_daily_loss_pct must be in (0, 100]")
        if not 0 < self.consistency_limit_pct <= 100:
            raise PropError("consistency_limit_pct must be in (0, 100]")
        if not 0 <= self.profit_target_pct <= 100 or self.min_trading_days < 0:
            raise PropError("profit_target_pct in [0, 100], min_trading_days >= 0")
        if not 0 < self.buffer_of_daily_room_pct <= 100:
            raise PropError("buffer_of_daily_room_pct must be in (0, 100]")
        if not 0 < self.per_order_max_pct <= 5:
            raise PropError("per_order_max_pct must be in (0, 5]")
        _hhmm(self.daily_reset_ist, "daily_reset_ist")
        _hhmm(self.weekend_close_utc, "weekend_close_utc")
        if self.session_window_ist is not None:
            start, end = self.session_window_ist
            if _hhmm(start, "session_window_ist.start") == _hhmm(end, "session_window_ist.end"):
                raise PropError("session_window_ist start and end must differ")
        if self.drawdown_type not in (None, "static", "trailing"):
            raise PropError("drawdown_type accepts only 'static' or 'trailing' (null blocks, fail closed)")
        if self.drawdown_type is not None and (self.max_drawdown_pct is None or not 0 < self.max_drawdown_pct < 100):
            raise PropError("max_drawdown_pct must be set in (0, 100) when drawdown_type is set")
        if self.drawdown_type is not None and self.drawdown_basis != "equity":
            raise PropError("drawdown_basis must be 'equity' (balance is not observed here)")
        if self.allowed_instruments is not None:
            if not self.allowed_instruments or not all(isinstance(s, str) for s in self.allowed_instruments):
                raise PropError("allowed_instruments must be a list of symbols")
            if "XAUUSD" not in self.allowed_instruments:
                raise PropError("XAUUSD must be on allowed_instruments when the list is set (plan 6.7)")
        if self.max_lots_total is not None and self.max_lots_total <= 0:
            raise PropError("max_lots_total must be > 0 when set")
        if self.max_positions is not None and self.max_positions < 1:
            raise PropError("max_positions must be >= 1 when set")

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "PropRules":
        """Strict: unknown keys are refused. Missing or null required fields raise PropError (see missing_fields)."""
        unknown = set(d) - set(TOP_LEVEL)
        if unknown:
            raise PropError(f"unknown prop field(s): {sorted(unknown)}")
        missing = missing_fields(d)
        if missing:
            raise PropError(f"prop_incomplete: missing or null {missing}")
        kw = {k: d[k] for k in TOP_LEVEL
              if k in d and k not in ("enabled", "news", "allowed_instruments", "session_window_ist")}
        kw.update(news=NewsRules.from_dict(d["news"]),
                  session_window_ist=_window(d.get("session_window_ist")),
                  allowed_instruments=tuple(d["allowed_instruments"]) if d.get("allowed_instruments") is not None
                  else None)
        if kw.get("max_positions") is not None:
            kw["max_positions"] = int(kw["max_positions"])
        kw["min_trading_days"] = int(kw["min_trading_days"])
        for k in ("weekend_hold_allowed", "automation_allowed"):
            if not isinstance(kw[k], bool):
                raise PropError(f"{k} must be true or false")
        return cls(**kw)

    # ---- derived ----
    @property
    def reset_utc(self) -> timedelta:
        return _ist_to_utc(self.daily_reset_ist)

    @property
    def weekend_cut_utc(self) -> timedelta:
        h, m = _hhmm(self.weekend_close_utc, "weekend_close_utc")
        return timedelta(hours=h, minutes=m)


def missing_fields(d: dict[str, Any]) -> list[str]:
    """Required fields that are absent or null (plan 6.7 rule 1). Nullable fields are not listed here."""
    out = [k for k in REQUIRED if d.get(k) is None]
    if isinstance(d.get("news"), dict):
        out += [f"news.{k}" for k in NEWS_REQUIRED if d["news"].get(k) is None]
    return out


@dataclass
class PropState:
    profile: str = ""
    status: str = ACTIVE
    fail_reason: str | None = None
    failed_at: str | None = None
    day: str | None = None
    day_start_equity: float | None = None
    peak_equity: float | None = None
    last_equity: float | None = None
    last_ts: str | None = None
    trading_days: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "PropState":
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})


class PropGuard:
    """Enforcement of plan 6.7. With rules=None (incomplete config) it refuses entries and does nothing else."""

    def __init__(self, rules: PropRules | None, state: PropState | None = None, incomplete: str = ""):
        self.r = rules
        self.incomplete = incomplete
        self.s = state or PropState(profile=rules.firm if rules else "")

    # ---- limits ----
    def floor(self) -> float:
        """Equity below this breaches the total loss limit (drawdown rule). None when not set."""
        r = self.r
        if r.drawdown_type is None:
            return float("nan")
        dd = r.account_size_usd * r.max_drawdown_pct / 100
        if r.drawdown_type == "static":
            return r.account_size_usd - dd
        peak = self.s.peak_equity if self.s.peak_equity is not None else r.account_size_usd
        return peak - dd

    def daily_room(self, equity: float) -> float:
        """Plan 6.7 rule 5: max_daily_loss_pct of the equity at the reset, minus losses since then."""
        base = self.s.day_start_equity if self.s.day_start_equity is not None else equity
        losses = max(0.0, base - equity)
        return self.r.max_daily_loss_pct / 100 * base - losses

    def buffer_room(self, equity: float) -> float:
        return self.r.buffer_of_daily_room_pct / 100 * self.daily_room(equity)

    def room(self, equity: float) -> tuple[float, float]:
        """(daily_room, total_room). Total room is None when no drawdown rule is set."""
        total = equity - self.floor() if self.r.drawdown_type else None
        return self.daily_room(equity), total

    # ---- day handling ----
    def _day(self, t: pd.Timestamp) -> str:
        return (t - self.r.reset_utc).strftime("%Y-%m-%d")

    def _blackout_windows(self, extra: Iterable[tuple[pd.Timestamp, pd.Timestamp]] = ()):
        n = self.r.news
        for item in n.blackout:
            yield utc_naive(item["start"]), utc_naive(item["end"])
        for start, end in extra:
            yield start, end

    def in_blackout(self, ts, extra: Iterable[tuple[pd.Timestamp, pd.Timestamp]] = ()) -> str | None:
        t = utc_naive(ts)
        for start, end in self._blackout_windows(extra):
            if start <= t <= end:
                return f"news blackout {start.isoformat()}..{end.isoformat()}"
        return None

    # ---- feeding equity ----
    def update(self, ts, equity: float) -> list[str]:
        """Feed mark-to-market equity at time ts. Returns status changes, for alerts."""
        if self.r is None:
            return []
        t = utc_naive(ts)
        s = self.s
        day = self._day(t)
        if s.day != day:
            s.day = day
            s.day_start_equity = s.last_equity if s.last_equity is not None else equity
        s.peak_equity = equity if s.peak_equity is None else max(s.peak_equity, equity)
        s.last_equity, s.last_ts = equity, t.isoformat()
        if s.status != ACTIVE:
            return []
        if self.r.drawdown_type and equity <= self.floor():
            return self._fail(t, f"total loss limit: equity {equity:.2f} <= floor {self.floor():.2f}")
        limit = self.r.max_daily_loss_pct / 100 * s.day_start_equity
        if s.day_start_equity - equity >= limit:
            return self._fail(t, f"daily loss limit: fell {s.day_start_equity - equity:.2f} "
                                 f"from day start {s.day_start_equity:.2f}")
        if self.r.phase == "challenge" and equity - self.r.account_size_usd >= \
                self.r.profit_target_pct / 100 * self.r.account_size_usd \
                and len(s.trading_days) >= self.r.min_trading_days:
            s.status = PASSED
            log.info("[prop] profit target reached at equity %.2f", equity)
            return [PASSED]
        return []

    def _fail(self, t: pd.Timestamp, reason: str) -> list[str]:
        self.s.status, self.s.fail_reason, self.s.failed_at = FAILED, reason, t.isoformat()
        log.error("[prop] FAILED: %s", reason)
        return [FAILED]

    # ---- decisions ----
    def weekend_blocked(self, ts) -> bool:
        """Plan 6.7 rule 4: no new entries from the Friday cut-off (UTC) to the end of the weekend."""
        if self.r.weekend_hold_allowed:
            return False
        t = utc_naive(ts)
        return t.weekday() >= 5 or (t.weekday() == 4 and t - t.normalize() >= self.r.weekend_cut_utc)

    def in_session_window(self, ts) -> bool:
        """Plan 6.7 rule 4, owner window: True when no window is set, or ts (UTC) falls inside it in IST."""
        if self.r is None or self.r.session_window_ist is None:
            return True
        sh, sm = _hhmm(self.r.session_window_ist[0], "session_window_ist.start")
        eh, em = _hhmm(self.r.session_window_ist[1], "session_window_ist.end")
        start, end = timedelta(hours=sh, minutes=sm), timedelta(hours=eh, minutes=em)
        ist = utc_naive(ts) + IST_OFFSET
        now = ist - ist.normalize()                       # time since IST midnight
        if start < end:
            return start <= now < end
        return now >= start or now < end                  # the window runs past midnight

    def must_flatten(self, ts) -> str | None:
        """Why every open position must close now, or None. Exits keep running on an incomplete config."""
        if self.s.status == FAILED:
            return f"prop account FAILED ({self.s.fail_reason})"
        if self.r is not None and self.weekend_blocked(ts):
            return "weekend close"
        return None

    def check_entry(self, ts, equity: float, open_positions: int, risk_amount: float, *,
                    symbol: str | None = None, open_risk: float = 0.0, open_lots: float = 0.0,
                    news_windows: Iterable[tuple[pd.Timestamp, pd.Timestamp]] = ()) -> tuple[bool, str]:
        """Plan 6.7 rules 1-11, in order. risk_amount is the planned stop risk of this order; open_risk and
        open_lots describe the positions already open."""
        s = self.s
        if self.r is None:
            return False, f"prop_incomplete: {self.incomplete}"
        if s.status != ACTIVE:
            return False, f"prop account {s.status}" + (f": {s.fail_reason}" if s.fail_reason else "")
        if not self.r.automation_allowed:                                            # rule 2
            return False, "prop: automation is not allowed on this account"
        if symbol is not None:                                                       # rule 3
            if self.r.allowed_instruments is None:
                return False, "prop: allowed_instruments is not set (blocks live)"
            if symbol not in self.r.allowed_instruments:
                return False, f"prop: {symbol} is not in allowed_instruments"
        if self.weekend_blocked(ts):                                                 # rule 4
            return False, "prop: no new entries in the weekend window"
        if not self.in_session_window(ts):                                           # rule 4, owner window
            return False, (f"prop: outside the session window "
                           f"{self.r.session_window_ist[0]}-{self.r.session_window_ist[1]} IST")
        daily, total = self.room(equity)
        if daily <= 0:                                                               # rule 5
            return False, "prop: daily loss room is used up"
        buf = self.buffer_room(equity)
        if open_risk + risk_amount > buf:                                            # rule 6
            return False, (f"prop: worst case {open_risk + risk_amount:.2f} exceeds the "
                           f"{self.r.buffer_of_daily_room_pct:g}% buffer {buf:.2f}")
        cap = min(self.r.per_order_max_pct / 100 * equity, buf - open_risk)          # rule 7
        if risk_amount > cap:
            return False, f"prop: order risk {risk_amount:.2f} exceeds the per-order cap {cap:.2f}"
        day_profit = equity - (s.day_start_equity if s.day_start_equity is not None else equity)
        total_profit = equity - self.r.account_size_usd
        if total_profit > 0 and day_profit > self.r.consistency_limit_pct / 100 * total_profit:   # rule 8
            return False, (f"prop: consistency rule: today's profit {day_profit:.2f} is over "
                           f"{self.r.consistency_limit_pct:g}% of total profit {total_profit:.2f}")
        if self.r.drawdown_type is None:                                             # rule 9
            return False, "prop: drawdown_not_set (blocks entries)"
        if equity - self.floor() - open_risk - risk_amount <= 0:
            return False, "prop: order would breach the drawdown floor"
        why = self.in_blackout(ts, news_windows)                                     # rule 10
        if why:
            return False, f"prop: {why}"
        if self.r.max_positions is not None and open_positions >= self.r.max_positions:   # rule 11
            return False, "prop: max open positions reached"
        if self.r.max_lots_total is not None and open_lots >= self.r.max_lots_total:
            return False, "prop: max lots reached"
        return True, "ok"

    def max_lots_for(self, equity: float, risk_per_lot: float, *, open_lots: float = 0.0,
                     open_risk: float = 0.0) -> float:
        """Largest lot size within the per-order cap, the buffer room, the drawdown floor and max_lots_total."""
        if self.r is None or risk_per_lot <= 0:
            return 0.0
        buf = self.buffer_room(equity)
        caps = [min(self.r.per_order_max_pct / 100 * equity, buf - open_risk) / risk_per_lot]
        if self.r.drawdown_type:
            caps.append((equity - self.floor() - open_risk) / risk_per_lot)
        if self.r.max_lots_total is not None:
            caps.append(self.r.max_lots_total - open_lots)
        return max(0.0, min(caps))

    def record_entry(self, ts) -> None:
        day = self._day(utc_naive(ts))
        if day not in self.s.trading_days:
            self.s.trading_days.append(day)

    def reset(self, ts) -> None:
        """Operator action only. Clears FAILED or PASSED and keeps the equity history."""
        self.s.status, self.s.fail_reason, self.s.failed_at = ACTIVE, None, None
        log.warning("[prop] status reset by operator at %s", utc_naive(ts).isoformat())

    def summary(self) -> dict[str, Any]:
        s = self.s
        out = {"profile": s.profile, "status": s.status, "fail_reason": s.fail_reason,
               "equity": s.last_equity, "floor": None, "peak_equity": s.peak_equity,
               "trading_days": len(s.trading_days), "incomplete": self.incomplete or None}
        if self.r is not None:
            out["min_trading_days"] = self.r.min_trading_days
            if self.r.drawdown_type:
                out["floor"] = self.floor()
        if s.last_equity is not None and self.r is not None:
            daily, total = self.room(s.last_equity)
            out.update(daily_room=daily, total_room=total)
        return out

    def state_dict(self) -> dict[str, Any]:
        return asdict(self.s)


def load_prop_config(path: Path = PROP_CONFIG) -> dict[str, Any]:
    if not path.exists():
        return {"enabled": False}
    return json.loads(path.read_text())


def guard_from_config(cfg: dict[str, Any], saved: dict[str, Any] | None) -> PropGuard:
    """Build the guard from config/prop.json and restore the saved state. A saved state of another firm is
    refused: the operator has to decide. Missing or invalid settings give an incomplete guard (no entries)."""
    try:
        rules = PropRules.from_dict(cfg)
        incomplete = ""
    except PropError as e:
        rules, incomplete = None, str(e)
        log.error("[prop] %s: entries are off", incomplete)
    firm = cfg.get("firm") or "unknown"
    if saved and saved.get("profile") not in (None, "", firm):
        raise PropError(f"saved prop state belongs to {saved.get('profile')!r}, but config firm is {firm!r}. "
                        f"Review the old account, then run: python -m algolab.framework.prop reset --confirm")
    state = PropState.from_dict(saved) if saved else PropState(profile=firm)
    state.profile = firm
    return PropGuard(rules, state, incomplete=incomplete)


# ---------- operator commands ----------

def main(argv: list[str] | None = None) -> int:
    from algolab.ops.state import now_utc, read_json, write_json

    ap = argparse.ArgumentParser(prog="python -m algolab.framework.prop",
                                 description="Funded-account rules: show, status, reset.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("show", help="validate config/prop.json and list the active rules")
    sub.add_parser("status", help="show the saved account status")
    r = sub.add_parser("reset", help="clear FAILED/PASSED (a person must run this)")
    r.add_argument("--confirm", action="store_true", help="required to reset")
    args = ap.parse_args(argv)

    cfg = load_prop_config()
    if args.cmd == "show":
        try:
            PropRules.from_dict(cfg)
            print(f"valid: {cfg.get('firm')} {cfg.get('phase')}, enabled={cfg.get('enabled', False)}")
        except PropError as e:
            print(f"INVALID (entries off): {e}")
        return 0
    saved = read_json(PROP_STATE, None, strict=True)
    if args.cmd == "status":
        print(json.dumps(saved or {"status": "no saved state"}, indent=2, default=str))
        return 0
    if not args.confirm:
        print("refusing to reset without --confirm")
        return 2
    if not saved:
        print("nothing to reset: no saved prop state")
        return 0
    saved.update(status=ACTIVE, fail_reason=None, failed_at=None)
    saved["reset_at"] = now_utc().isoformat()
    write_json(PROP_STATE, saved)
    print(f"reset: {saved.get('profile')} is ACTIVE again")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
