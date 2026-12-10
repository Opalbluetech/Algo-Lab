"""One scan-and-review cycle. Run by a systemd timer every 15 minutes.

Fail-closed: if the kill switch is on, the account state is stale or missing,
the market data is stale, or a loss limit is hit, the cycle halts and sends no trade alerts.
This module never places orders. Execution is a separate, explicit step."""
import json
import logging
import sys

from algolab.agent.multi_agent import Orchestrator
from algolab.ops import alerts, news_scraper
from algolab.ops.risk import check_limits
from algolab.ops.state import (ROOT, LockBusy, cycle_lock, engage_kill, kill_switch_on, minutes_since,
                               now_utc, ops_config, read_json, write_json)
from algolab.profile import load_profile

log = logging.getLogger("algolab.pipeline")
REPORT_DIR = ROOT / "reports"


def _symbols(ops: dict) -> list[str]:
    """Health and freshness check symbols: ENABLED framework.json symbols only (plan Phase 8). A disabled,
    not-yet-validated symbol is not checked, so it cannot raise a false stale-data alert. Falls back to ops.json
    when framework.json has no symbols key yet."""
    from algolab.framework.scope import enabled_symbols
    return enabled_symbols(ROOT, ops["symbols"])


def stale_symbols(p: dict, symbols: list[str], max_age_minutes: float) -> list[str]:
    """Symbols whose HTF file is missing, older than the limit, or dated in the future (clock skew). Each symbol
    is checked on its own, so one frozen feed cannot hide behind fresh ones (audit M2). An empty list fails."""
    if not symbols:
        return ["(no symbols configured)"]
    out = []
    htf = p["scanner"]["htf"]
    for s in symbols:
        f = ROOT / p["data_dir"] / f"{s}_{htf}.csv"
        if not f.exists():
            out.append(s)
            continue
        age = (now_utc().timestamp() - f.stat().st_mtime) / 60
        if age < 0:
            log.error("data file %s is dated in the future (clock skew): treated as stale", f.name)
        if age < 0 or age > max_age_minutes:
            out.append(s)
    return out


def guard(p: dict, ops: dict) -> tuple[bool, str, dict]:
    """Return (may_trade, reason, account). Any doubt means no trade alerts."""
    if kill_switch_on():
        return False, "kill switch active (state/KILL)", {}

    acct = read_json("account.json")
    if not acct:
        return False, "no account state from the Windows sync", {}
    age = minutes_since(acct["ts"])
    if age < 0:
        # A timestamp in the future means the Windows clock is ahead. A negative age would pass the freshness
        # check forever, so it counts as stale (audit L6).
        log.error("account timestamp is %.1f min in the future (clock skew)", -age)
        return False, "account timestamp is in the future (clock skew): treated as stale", acct
    if age > ops["pipeline"]["max_account_age_minutes"]:
        return False, "account state is stale", acct

    stale = stale_symbols(p, _symbols(ops), ops["pipeline"]["max_data_age_minutes"])
    if stale:
        return False, "market data missing or stale for " + ", ".join(stale), acct

    ok_r, why_r, breach = check_limits(float(acct["equity"]), ops["risk"],
                                       net_deposits=float(acct.get("net_deposits", 0.0)))
    if breach:
        engage_kill(why_r)
        alerts.send("KILL SWITCH engaged: " + why_r +
                    ". Review, then delete state/KILL to resume.", "CRITICAL")
        return False, why_r, acct
    if not ok_r:
        return False, why_r, acct
    return True, "ok", acct



def news_hooks() -> None:
    """Plan 6.8, ops path only: the once-a-day calendar fetch, then the stale and inactive alerts. Never raises:
    a broken news block must not stop the trading cycle (the framework then fails closed on its own)."""
    from algolab.framework.prop import NewsRules, PropError, load_prop_config
    try:
        rules = NewsRules.from_dict(load_prop_config()["news"])
    except (PropError, KeyError, OSError, ValueError) as e:
        log.error("news block unreadable (%s): news hooks skipped", type(e).__name__)
        return
    news_scraper.refresh(rules)
    news_scraper.check_status(rules)
    news_scraper.manual_list_check(rules)


def run_cycle() -> dict:
    p = load_profile()
    ops = ops_config()
    news_hooks()
    may_trade, reason, acct = guard(p, ops)
    report = {"ts": now_utc().isoformat(), "may_trade": may_trade,
              "reason": reason, "dry_run": p["dry_run"], "take": []}

    if may_trade:
        result = Orchestrator(p).run(int(acct.get("open_positions", 0)))
        seen = read_json("seen_signals.json", {}, strict=True)
        mode = "DRY RUN" if p["dry_run"] else "LIVE"
        # Alerts are labelled, not blocked, when the strategy is not validated (audit M3).
        from algolab.backtest.validate import validation_gate
        validated, vwhy = validation_gate()
        if not validated:
            mode += f" | UNVALIDATED: {vwhy}"
        for d in result["take"]:
            key = f'{d["symbol"]}|{d["side"]}|{d["time"]}'
            if key in seen:
                continue                     # already alerted for this closed bar
            text = (f'{d["symbol"]} {d["side"]} on {p["scanner"]["htf"]} | close {d.get("close")} | '
                    f'ARMED at fib {d.get("entry_level", 0):.5f} (floor {d.get("floor", 0):.5f}) | '
                    f'conf {d.get("confidence")} | {d.get("reason", "")} | {mode}')
            delivered = alerts.send(text, "WARNING")
            report["take"].append({**d, "alerted": delivered})
            if delivered:                    # only a delivered alert counts as sent; otherwise retried next cycle
                seen[key] = now_utc().isoformat()
        # keep 7 days of dedupe history
        write_json("seen_signals.json", {k: v for k, v in seen.items() if minutes_since(v) < 7 * 24 * 60})
        report["reviewed"] = len(result["reviewed"])

    REPORT_DIR.mkdir(exist_ok=True)
    stamp = now_utc().strftime("%Y%m%dT%H%M%SZ")
    (REPORT_DIR / f"cycle_{stamp}.json").write_text(json.dumps(report, indent=2, default=str))
    write_json("last_cycle.json", report)
    log.info("cycle done: may_trade=%s reason=%s new_signals=%d",
             may_trade, reason, len(report["take"]))
    return report


def main() -> int:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    try:
        with cycle_lock("ops"):                  # two overlapping timer runs cannot both alert (audit L5)
            run_cycle()
        return 0
    except LockBusy:
        log.warning("another ops cycle is running: this run is skipped")
        return 0
    except Exception as e:
        log.exception("pipeline cycle failed")
        write_json("last_cycle.json", {"ts": now_utc().isoformat(),
                                       "error": f"{type(e).__name__}: {e}"})
        alerts.send(f"pipeline cycle failed: {type(e).__name__}", "CRITICAL",
                    key="pipeline-error", cooldown_min=60)
        return 1


if __name__ == "__main__":
    sys.exit(main())
