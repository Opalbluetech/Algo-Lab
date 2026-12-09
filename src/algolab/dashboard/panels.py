"""Panels for the FastAPI dashboard: status, trades, open positions, risk, signals, equity, alerts,
tokens, and the validate job.

Standard library only (journal and validate are imported inside the functions that need them), so the logic is
testable without the web stack. Every reader returns an empty value when its file is missing.

Nothing here changes trading settings or places orders. The one write is the validate job: it runs the repo's own
`algolab validate` command in the background and records its outcome in state/validate_job.json."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from glob import glob
from pathlib import Path
from typing import Any

from algolab.ops import automation
from algolab.ops import state as st
from algolab.ops.risk import adjusted_equity
from algolab.profile import ROOT

WARN_AT = 0.7                 # a limit shows "warn" once 70% of it is used
JOB_STALE_MIN = 90            # a validate job "running" longer than this is treated as left behind
JOB_FILE = "validate_job.json"
_job_lock = threading.Lock()


class JobBusy(RuntimeError):
    pass


def _read(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def _round(x: Any, nd: int = 2) -> Any:
    try:
        return round(float(x), nd)
    except (TypeError, ValueError):
        return None


def dry_run(root: Path = ROOT) -> bool:
    """DRY_RUN from the environment when set, otherwise from the active profile. Defaults to True."""
    env = os.getenv("DRY_RUN")
    if env is not None:
        return env.strip().lower() != "false"
    name = os.getenv("ALGOLAB_PROFILE", "local")
    return bool(_read(Path(root) / "config" / "profiles" / f"{name}.json", {}).get("dry_run", True))


# ---------- validation and status ----------

def validation(root: Path = ROOT) -> dict:
    """passed / failed / stale / not_run. Stale means the settings changed after the last validation, so the
    report no longer describes what would trade."""
    rep = _read(Path(root) / "reports" / "validation.json")
    if not rep:
        return {"state": "not_run", "passed": False,
                "reasons": ["no validation report yet: run validation"]}
    try:
        from algolab.backtest import validate as v
        current = v.config_fingerprint()
    except Exception:                       # cannot compute the fingerprint: do not claim it is current
        current = None
    if current is None or rep.get("fingerprint") != current:
        return {"state": "stale", "passed": False,
                "reasons": ["settings changed since the last validation: run validation again"]}
    return {"state": "passed" if rep.get("passed") else "failed", "passed": bool(rep.get("passed")),
            "reasons": rep.get("reasons", [])}


def _kill_reason() -> str:
    """The KILL file is "<UTC timestamp> <reason>". Returns only the reason."""
    f = st.STATE_DIR / "KILL"
    try:
        text = f.read_text(encoding="utf-8").strip() if f.exists() else ""
    except OSError:
        return ""
    parts = text.split(" ", 1)
    return parts[1] if len(parts) == 2 else text


def status(root: Path = ROOT) -> dict:
    """Trading state and everything that is stopping it, in one place."""
    kill = st.kill_switch_on()
    val = validation(root)
    fw = st.read_json("framework_last_cycle.json", {}) or {}
    auto = automation.is_enabled()
    halts: list[str] = []
    if kill:
        halts.append("kill switch on: " + (_kill_reason() or "no reason recorded"))
    if not auto:
        halts.append("automation off: press Start to allow new entries")
    if not _framework_enabled(root):
        halts.append("framework disabled in config/framework.json")
    if not val["passed"]:
        halts.append(f"validation {val['state']}")
    for name in ("risk.json", "framework_positions.json"):     # fail closed: an unreadable state file stops trading
        try:
            st.read_json(name, {}, strict=True)
        except st.StateCorrupt:
            halts.append(f"{name} is unreadable: trading stopped (fail closed)")
    if fw.get("error"):
        halts.append("last framework cycle failed: " + str(fw["error"]))
    elif fw and fw.get("may_trade") is False:
        halts.append(str(fw.get("reason", "new entries blocked")))
    return {"trading_enabled": not kill, "can_trade": not halts, "kill": kill, "automation": auto,
            "kill_reason": _kill_reason() if kill else "",
            "dry_run": dry_run(root), "validation": val, "halts": halts,
            "last_cycle": fw.get("ts"), "cycle_error": fw.get("error")}


def _framework_enabled(root: Path) -> bool:
    """config/framework.json "enabled": true. A missing or unreadable file counts as disabled."""
    return (_read(Path(root) / "config" / "framework.json", {}) or {}).get("enabled") is True


# ---------- journal: trades and open positions ----------

def trades(limit: int = 100) -> list[dict]:
    from algolab.ops import journal
    rows = journal.read(limit)[::-1]
    out = []
    for r in rows:
        out.append({"time": r.get("ts", ""), "kind": r.get("kind", ""), "strategy": r.get("strategy", ""),
                    "symbol": r.get("symbol", ""), "side": r.get("side", ""),
                    "entry": r.get("entry", r.get("price", "")), "sl": r.get("sl", ""),
                    "pnl": _round(r.get("pnl")) if r.get("pnl") is not None else
                    ("unknown" if r.get("kind") == "close" else ""),
                    "R": _round(r.get("r")) if r.get("r") is not None else ""})
    return out


def open_positions() -> list[dict]:
    """Framework trades that were opened and have no close line yet. Only rows with a broker ticket are
    considered: a row without one cannot be matched to its close, so it is not shown as open."""
    from algolab.ops import journal
    rows = journal.read()
    closed = {r.get("ticket") for r in rows if r.get("kind") == "close"}
    out = []
    for r in rows:
        if r.get("kind") != "open" or r.get("ticket") is None or r.get("ticket") in closed:
            continue
        out.append({"time": r.get("ts", ""), "ticket": r.get("ticket"), "symbol": r.get("symbol", ""),
                    "side": r.get("side", ""), "strategy": r.get("strategy", ""), "lots": r.get("lots"),
                    "entry": r.get("entry"), "sl": r.get("sl"), "tp": r.get("tp")})
    return out


# ---------- risk ----------

def _ratio_status(ratio: float) -> str:
    return "breach" if ratio >= 1 else ("warn" if ratio >= WARN_AT else "ok")


def kill_figures(fw: dict) -> tuple[dict | None, str]:
    """The figures the kill switch works from (ops/risk.py check_limits), rebuilt from the last cycle's raw equity
    and deposits and the risk.json baseline. The same adjusted_equity() and baseline rule, so the panel and the
    kill switch agree (audit D3). Returns (figures, "") or (None, reason) when a part cannot be read: the panel
    then shows unknown (audit D4), never a figure that could look ok."""
    try:
        rk = st.read_json("risk.json", {}, strict=True) or {}
    except st.StateCorrupt:
        return None, "risk.json is unreadable: unknown (trading is stopped)"
    if fw.get("net_deposits") is None:
        return None, "the last cycle did not record deposits: unknown until the next cycle"
    raw = float(fw["equity"])
    net = float(fw["net_deposits"])
    base = float(rk["deposits_base"]) if "deposits_base" in rk else net     # as check_limits: first record = baseline
    adj = adjusted_equity(raw, net, base)
    peak = max(float(rk.get("peak", adj)), adj)
    day_start = float(rk["day_start"]) if rk.get("day") == _today() else adj
    return {"raw": raw, "adj": adj, "peak": peak, "day_start": day_start}, ""


def risk(root: Path = ROOT) -> dict:
    """Daily loss and drawdown used against the limits in ops.json, and the prop-firm limits when a profile is
    active. The figures are the kill switch's own (kill_figures): they lag by one cycle, like the kill switch."""
    ops_risk = (_read(Path(root) / "config" / "ops.json", {}) or {}).get("risk", {})
    prop = _read(Path(root) / "config" / "prop.json", {}) or {}
    mode = "prop" if prop.get("enabled") else "personal"      # the account type decides which rules are shown
    fw = st.read_json("framework_last_cycle.json", {}) or {}
    if fw.get("equity") is None:
        return {"equity": None, "items": [], "mode": mode, "note": "no cycle has run yet"}
    figs, why = kill_figures(fw)
    items = []

    def add(name: str, used, limit: float | None, note: str = "") -> None:
        if not limit or limit <= 0:
            return
        if figs is None:
            items.append({"name": name, "used_pct": None, "limit_pct": round(limit * 100, 2),
                          "status": "unknown", "note": why})
            return
        used = max(used(figs), 0.0)
        items.append({"name": name, "used_pct": round(used * 100, 2), "limit_pct": round(limit * 100, 2),
                      "status": _ratio_status(used / limit), "note": note})

    def daily(f) -> float:
        return (f["day_start"] - f["adj"]) / f["day_start"] if f["day_start"] else 0.0

    def drawdown(f) -> float:
        return (f["peak"] - f["adj"]) / f["peak"] if f["peak"] else 0.0

    if mode == "personal":
        add("Daily loss (ops)", daily, ops_risk.get("max_daily_loss"), "since today's first cycle")
        add("Drawdown (ops, kill switch)", drawdown, ops_risk.get("max_drawdown_kill"),
            "from the highest equity seen")

    firm = prop.get("firm")
    if mode == "prop" and firm:
        add("Daily loss (prop)", daily, (prop.get("max_daily_loss_pct") or 0) / 100, f"firm {firm}"
            + ("" if prop.get("enabled") else ", enforcement off"))
        start_bal = float(prop.get("account_size_usd") or 0)
        if start_bal and prop.get("max_drawdown_pct"):
            add("Drawdown (prop)", lambda f: (start_bal - f["adj"]) / start_bal,
                float(prop["max_drawdown_pct"]) / 100, f"vs account size, {prop.get('drawdown_type') or 'not set'}")
    return {"equity": round(float(fw["equity"]), 2), "items": items, "mode": mode,
            "note": "" if figs else why}


# ---------- home page (audit D1, D8) ----------

def _perf(rows: list[dict]) -> dict:
    """Headline figures from the journal. Win rate and profit factor use broker P&L only (closes with pnl None are
    left out). EV and R multiple add up the journal's own r values: R is never computed here (audit D7).
    A figure with nothing to count is None, shown as "no data"."""
    closes = [r for r in rows if r.get("kind") == "close"]
    pnls = [float(r["pnl"]) for r in closes if r.get("pnl") is not None]
    rs = [float(r["r"]) for r in closes if r.get("r") is not None]
    won = sum(p for p in pnls if p > 0)
    lost = -sum(p for p in pnls if p < 0)
    return {
        "closed_trades": len(pnls),                       # with broker P&L, the ones the stats use
        "unknown_pnl_closes": sum(1 for r in closes if r.get("pnl") is None),
        "win_rate_pct": round(100 * sum(1 for p in pnls if p > 0) / len(pnls), 1) if pnls else None,
        "profit_factor": round(won / lost, 2) if lost > 0 else None,
        "ev_r": round(sum(rs) / len(rs), 2) if rs else None,
        "r_multiple": round(sum(rs), 2) if rs else None,
        "pnl_total": round(sum(pnls), 2) if pnls else None,
    }


def _symbol_currencies(symbol: str) -> list[str]:
    """EURUSD -> [EUR, USD]. Anything that is not a six-letter pair gives nothing (no news match)."""
    sym = str(symbol).upper()
    return [sym[:3], sym[3:]] if len(sym) == 6 and sym.isalpha() else []


def news(root: Path = ROOT, now: datetime | None = None) -> dict:
    """The next two news events (start not yet reached) for the currencies of the traded symbols, with times in IST.
    Nothing is fetched here: it reads the cache the scraper wrote."""
    from algolab.dashboard import trade_setup
    from algolab.framework import prop as PR
    from algolab.ops import news_scraper as NS
    raw = (_read(Path(root) / "config" / "prop.json", {}) or {}).get("news")
    if not raw:
        return {"status": "off", "events": []}
    try:
        rules = PR.NewsRules.from_dict(raw)
    except Exception as e:                                   # a bad news block is shown, not hidden
        return {"status": "error", "events": [], "note": str(e)}
    _, status = NS.windows_for_gate(rules, now)
    cache = st.read_json(NS.NEWS_STATE, {}) or {}
    symbols = (trade_setup.read_setup(root) or {}).get("symbols") or []
    wanted = {c for sym in symbols for c in _symbol_currencies(sym)}
    now_ist = PR.utc_naive(now or datetime.now(timezone.utc)) + PR.IST_OFFSET
    events = []
    for ev in cache.get("events", []) or []:
        if ev.get("currency") not in wanted:
            continue
        t = datetime.fromisoformat(ev["time_utc"])
        if t < PR.utc_naive(now or datetime.now(timezone.utc)):
            continue
        events.append({"title": ev.get("title", ""), "currency": ev["currency"], "time_utc": ev["time_utc"],
                       "time_ist": (t + PR.IST_OFFSET).strftime("%b %d %H:%M IST")})
    events.sort(key=lambda e: e["time_utc"])
    return {"status": status, "symbols": symbols, "events": events[:2], "as_of_ist": now_ist.strftime("%H:%M IST")}


def home(root: Path = ROOT) -> dict:
    """Everything the home page shows, read from state files and the journal. Nothing is simulated: a value
    with no data is None and the page says "no data". `source` is always "state"."""
    from algolab.ops import journal
    s = status(root)
    rk = risk(root)
    fw = st.read_json("framework_last_cycle.json", {}) or {}
    rows = journal.read()
    eq_now = round(float(fw["equity"]), 2) if fw.get("equity") is not None else None
    figs = kill_figures(fw)[0] if eq_now is not None else None
    today = round(figs["adj"] - figs["day_start"], 2) if figs else None
    positions = open_positions()
    return {
        "source": "state",
        "has_data": bool(rows) or eq_now is not None,
        "as_of": fw.get("ts"),
        "dry_run": s["dry_run"], "can_trade": s["can_trade"], "halts": s["halts"],
        "automation": s["automation"], "kill": s["kill"], "validation": s["validation"]["state"],
        "perf": _perf(rows),
        "equity": eq_now, "today_pnl": today,
        "open_positions": len(positions),
        "risk": {"items": rk["items"], "note": rk.get("note", "")},
        "tokens": tokens(root),
        "trades": trades(12),
        "positions": positions,
        "signals": signals(8, root),
        "equity_rows": equity(500),
        "strategies": strategies(rows, root),
        "neural": neural_nodes(rows, root),
        "news": news(root),
    }


# ---------- neural shell: strategies and the pipeline nodes, from config and the journal ----------

# Short labels for the dashboard only. config/framework.json and the journal keep the full names.
SHORT_NAMES = {
    "seq_engulfing": "Engulf",
    "seq_engulfing_fail": "Engulf fail",
    "seq_ocl": "OCL",
    "seq_ocl_sell_fail_top": "OCL sell top",
    "seq_ocl_sell_fail_bottom": "OCL sell bottom",
}


def strategies(rows: list[dict], root: Path = ROOT) -> list[dict]:
    """Every strategy in config/framework.json with its closed-trade figures from the journal. A figure with nothing
    to count is None. Enabled strategies are listed first."""
    cfg = _read(Path(root) / "config" / "framework.json", {}) or {}
    fw = st.read_json("framework_last_cycle.json", {}) or {}
    last = {r.get("strategy"): r for r in (fw.get("framework") or {}).get("results", [])}
    out = []
    for s in cfg.get("strategies", []) or []:
        name = str(s.get("type", ""))
        closes = [r for r in rows if r.get("kind") == "close" and r.get("strategy") == name]
        pnls = [float(r["pnl"]) for r in closes if r.get("pnl") is not None]
        lr = last.get(name)
        out.append({"name": name, "short": SHORT_NAMES.get(name, name), "enabled": bool(s.get("enabled")),
                    "trades": len(closes),
                    "win_rate_pct": round(100 * sum(p > 0 for p in pnls) / len(pnls), 1) if pnls else None,
                    "pnl": round(sum(pnls), 2) if pnls else None,
                    "last": (("EXECUTED" if lr.get("executed") else (lr.get("why") or "not placed")) if lr else None)})
    out.sort(key=lambda x: (not x["enabled"], -(x["pnl"] or 0)))
    return out


def neural_nodes(rows: list[dict], root: Path = ROOT) -> list[dict]:
    """The pipeline shown in the neural shell, one node per stage. state is ok, warn, bad, off or nodata. Nothing
    here is invented: a stage with no record says nodata."""
    from algolab.dashboard import neural, trade_setup
    fw = st.read_json("framework_last_cycle.json", {}) or {}
    s = status(root)
    nodes = []
    age = None
    if fw.get("ts"):
        try:
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(str(fw["ts"]).replace("Z", "+00:00"))).total_seconds()
        except ValueError:
            age = None
    if age is None:
        nodes.append({"label": "DATA", "state": "nodata", "text": "no data"})
    else:
        nodes.append({"label": "DATA", "state": "ok" if 0 <= age < 900 else "warn",
                      "text": f"last cycle {int(max(age, 0) // 60)} min ago"})
    enabled = [x for x in strategies(rows, root) if x["enabled"]]
    nodes.append({"label": "STRATEGIES", "state": "ok" if enabled else "off",
                  "text": f"{len(enabled)} enabled" if enabled else "none enabled"})
    v = s["validation"]["state"]
    nodes.append({"label": "GATE", "state": {"passed": "ok", "not_run": "warn"}.get(v, "bad"), "text": v})
    if s["kill"]:
        bot = ("bad", "kill switch on")
    elif s["automation"]:
        bot = ("ok", "automation on")
    else:
        bot = ("warn", "automation off")
    nodes.append({"label": "BOT", "state": bot[0], "text": bot[1]})
    opens = [r for r in rows if r.get("kind") == "open"]
    nodes.append({"label": "ORDER", "state": "ok" if opens else "nodata",
                  "text": f"last open {opens[-1].get('ts', '')}" if opens else "no data"})
    accts = [a for a in neural.read_accounts(root) if a.get("enabled")]
    nodes.append({"label": "ACCOUNTS", "state": "ok" if accts else "off",
                  "text": f"{len(accts)} enabled" if accts else "none enabled"})
    try:
        syms = (trade_setup.read_setup(root) or {}).get("symbols") or []
    except (OSError, ValueError, KeyError, TypeError):
        syms = []
    nodes.append({"label": "SYMBOLS", "state": "ok" if syms else "off",
                  "text": ", ".join(syms) if syms else "none set"})
    return nodes


# ---------- signals, equity, alerts ----------

def signals(limit: int = 50, root: Path = ROOT, now: datetime | None = None) -> list[dict]:
    """Scanner log: live entries only. A cycle report or the last framework cycle counts only when it is newer than
    scanner_log_max_age_minutes (config/dashboard.json), and an entry with no symbol is left out."""
    cfg = _read(Path(root) / "config" / "dashboard.json", {}) or {}
    max_age = timedelta(minutes=float(cfg.get("scanner_log_max_age_minutes", 60)))
    now = now or datetime.now(timezone.utc)

    def fresh(ts) -> bool:
        try:
            t = datetime.fromisoformat(str(ts))
        except (TypeError, ValueError):
            return False
        if t.tzinfo is None:
            t = t.replace(tzinfo=timezone.utc)
        return timedelta(0) <= now - t <= max_age

    out: list[dict] = []
    for f in sorted(glob(str(Path(root) / "reports" / "cycle_*.json")))[-20:]:
        rep = _read(Path(f), {}) or {}
        if not fresh(rep.get("ts")):
            continue
        for hit in rep.get("take", []):
            if not hit.get("symbol"):
                continue
            out.append({"time": hit.get("time") or rep.get("ts") or "", "symbol": hit.get("symbol"),
                        "side": hit.get("side"), "rsi": hit.get("rsi", ""),
                        "confidence": hit.get("confidence", ""), "reason": hit.get("reason", "")})
    fw = st.read_json("framework_last_cycle.json", {}) or {}
    if fresh(fw.get("ts")):
        for r in (fw.get("framework") or {}).get("results", []):
            if not r.get("symbol"):
                continue
            verdict = "EXECUTED" if r.get("executed") else (r.get("why") or "not placed")
            out.append({"time": fw.get("ts") or "", "symbol": r.get("symbol"), "side": r.get("side"),
                        "rsi": "", "confidence": "", "reason": f"{verdict} ({r.get('strategy', '')})"})
    out.sort(key=lambda x: str(x.get("time") or ""), reverse=True)
    return out[:limit]


def equity(limit: int = 500) -> list[dict]:
    try:
        lines = (st.STATE_DIR / "equity_history.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    rows = []
    for line in lines[-limit:]:
        try:
            rec = json.loads(line)
            rows.append({"ts": rec["ts"], "equity": float(rec["equity"])})
        except (ValueError, KeyError, TypeError):
            continue                       # a torn line is skipped, never fatal
    return rows


def alerts() -> list[dict]:
    """Last time each alert type was delivered (alerts.json keeps one timestamp per type)."""
    sent = st.read_json("alerts.json", {}) or {}
    return sorted(({"key": k, "last_sent": v} for k, v in sent.items()),
                  key=lambda r: str(r["last_sent"]), reverse=True)


# ---------- tokens ----------


def autotune(root: Path = ROOT) -> dict:
    """Read-only summary of the last optimizer run and any candidate waiting for approval.
    Applying a candidate stays a manual step (algolab optimize --apply)."""
    rep = _read(Path(root) / "reports" / "autotune_latest.json", {}) or {}
    trials = rep.get("trials") or []
    best = None
    scored = [t for t in trials if isinstance(t.get("score"), (int, float))]
    if scored:
        top = max(scored, key=lambda t: t["score"])
        best = {k: v for k, v in top.items() if k != "number"}      # score, trades and the searched params
    pending = st.read_json("pending_candidate.json", None)
    return {"trials": len(trials), "applied": bool(rep.get("applied")),
            "rolled_back": bool(rep.get("rolled_back")), "reasons": (rep.get("reasons") or [])[:5],
            "best": best, "ran": bool(rep), "pending": pending}


def tokens(root: Path = ROOT) -> dict:
    s = st.read_json("tokens.json", {}) or {}
    limit = int((_read(Path(root) / "config" / "llm.json", {}) or {}).get("daily_token_budget", 0))
    today = s.get("day") == _today()
    used = int(s.get("used", 0)) if today else 0
    return {"day": _today(), "used": used, "limit": limit,
            "ratio": round(used / limit, 3) if limit else 0,
            "calls": int(s.get("calls", 0)) if today else 0,
            "cached": len(s.get("cache", {})) if today else 0}


# ---------- validate job (the only write here) ----------

def validate_job() -> dict:
    return st.read_json(JOB_FILE, None) or {"state": "idle"}


def _job_running(job: dict) -> bool:
    if job.get("state") != "running":
        return False
    try:
        return st.minutes_since(job["started"]) < JOB_STALE_MIN
    except (KeyError, ValueError, TypeError):
        return False


def start_validate(root: Path = ROOT, *, background: bool = True,
                   command: list[str] | None = None) -> dict:
    """Run `algolab validate` (or `command`, for tests) and record the outcome. One job at a time.
    The caller must check DASH_ALLOW_WRITES first."""
    cmd = command or [sys.executable, "-m", "algolab.cli", "validate"]
    with _job_lock:
        if _job_running(validate_job()):
            raise JobBusy("a validation is already running")
        job = {"state": "running", "started": _now(), "finished": None, "returncode": None, "tail": ""}
        st.write_json(JOB_FILE, job)

    def run() -> None:
        try:
            p = subprocess.run(cmd, cwd=str(root), capture_output=True, text=True, timeout=3600)
            done = {"state": "done" if p.returncode == 0 else "failed", "returncode": p.returncode,
                    "tail": (p.stdout + p.stderr)[-2000:]}
        except (OSError, subprocess.SubprocessError) as e:
            done = {"state": "failed", "returncode": None, "tail": f"{type(e).__name__}: {e}"}
        st.write_json(JOB_FILE, {**job, **done, "finished": _now()})

    if background:
        threading.Thread(target=run, daemon=True).start()
    else:
        run()
    return validate_job()
