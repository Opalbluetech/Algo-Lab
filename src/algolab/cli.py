"""`algolab` command. One entry point for setup checks, validation, dashboard, status and kill switch.

  algolab doctor      check install, config, data and validation
  algolab validate    out-of-sample gate (required before live trading)
  algolab dashboard   start the web dashboard
  algolab status      one-screen summary
  algolab kill        block new entries (open positions are still managed and exited)
  algolab resume      allow trading again (after you have reviewed the cause)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from algolab.ops.state import STATE_DIR, engage_kill, kill_switch_on, read_json
from algolab.profile import ROOT, load_profile

REQUIRED_CONFIG = ["config/backtest.json",
                   "config/validation.json", "config/live.json", "config/llm.json",
                   "config/ops.json"]


def platform_rows(plat: str, wineprefix: str | None) -> list[tuple[bool, str, str]]:
    """Platform rows for doctor. Windows runs MT5 natively. Linux (VPS, Codespaces) runs it through the Wine
    prefix, so the live cycle needs the Windows Python inside that prefix."""
    if plat == "win32":
        return [(True, "operating system", "Windows (native MT5 Python)")]
    prefix = Path(wineprefix or Path.home() / ".mt5_wine")
    wine_py = prefix / "drive_c" / "Python313" / "python.exe"
    return [
        (True, "operating system", plat),
        (wine_py.exists(), "Windows Python in Wine (live)", str(wine_py) if wine_py.exists() else "missing: run scripts/wine/setup_wine_mt5.sh"),
    ]


def cmd_doctor(_) -> int:
    from algolab.backtest.validate import validation_gate
    from algolab.live.adapter import _installed_version
    from algolab.profile import ROOT as root

    p = load_profile()
    rows: list[tuple[bool, str, str]] = []
    rows.append((sys.version_info >= (3, 13), "python >= 3.13", sys.version.split()[0]))
    rows.extend(platform_rows(sys.platform, os.getenv("MT5_WINEPREFIX")))
    if sys.platform == "win32":
        ver = _installed_version()
        rows.append((ver != "not installed", "MetaTrader5 package (Windows)", ver))
    else:
        rows.append((True, "MetaTrader5 package (Windows only)", "not required on this OS"))
    for f in REQUIRED_CONFIG:
        rows.append(((root / f).exists(), f, "found" if (root / f).exists() else "missing"))
    rows.append((bool(p["ollama"]["url"]), "OLLAMA_URL set", p["ollama"]["url"] or "not set"))
    alert = bool(os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("ALERT_WEBHOOK_URL"))
    rows.append((alert, "alert channel configured", "telegram/webhook" if alert else "none"))
    csvs = len(list((root / p["data_dir"]).glob("*.csv")))
    rows.append((csvs > 0, "market data files", f"{csvs} csv"))
    ok_v, why_v = validation_gate()
    rows.append((ok_v, "strategy validation", why_v))
    from algolab.ops.secrets import secret_status
    sec_ok, sec_detail = secret_status(root / ".env")
    rows.append((sec_ok, "secrets in .env", sec_detail))
    rows.append((p["dry_run"], "DRY_RUN (safe default is true)",
                 "true" if p["dry_run"] else "FALSE - live orders enabled"))

    for ok, name, detail in rows:
        print(f"{'OK  ' if ok else 'FAIL'} {name:<32} {detail}")
    return 0 if all(r[0] for r in rows) else 1



def cmd_validate(_) -> int:
    from algolab.backtest.validate import run_validation
    r = run_validation()
    fw = r["framework"]
    print(json.dumps({"passed": r["passed"], "reasons": r["reasons"],
                      "replayed_types": fw.get("types", []), "trades": fw.get("trades", 0),
                      "net": fw.get("net", 0.0), "profit_factor": fw.get("profit_factor")}, indent=2))
    return 0 if r["passed"] else 2


def cmd_dashboard(_) -> int:
    from algolab.dashboard.api import main as dashboard_main
    dashboard_main()
    return 0


def cmd_select(args) -> int:
    from algolab.optimize.selection import SelectRefused, apply_selection
    try:
        r = apply_selection(dry_run=not getattr(args, "apply", False))
    except SelectRefused as e:
        print(f"select: {e}", file=sys.stderr)
        return 2
    print(json.dumps({"top_n": r["top_n"], "keep": r["keep"],
                      "changes": r["changes"], "ranks": r["ranks"]},
                     indent=2, default=str))
    return 0


def cmd_promote(args) -> int:
    """List discovery candidates, or promote one (rank) into framework.json as a DISABLED entry."""
    from algolab import discovery_factory as df_mod
    from algolab import discovery_promote as dp
    try:
        if getattr(args, "symbol", None):
            res = dp.promote_symbol(ROOT, args.symbol)
            print(f"new-symbol gate passed for {res['symbol']}: {res['staged_cells']} DISABLED matrix cells "
                  f"staged across {len(res['rows'])} strategies. Next: algolab validate, then enable by hand.")
            return 0
        if not args.rank:
            for i, c in enumerate(dp.list_candidates(ROOT), 1):
                ok, why = df_mod.live_compatible(c["genome"], ltf=c.get("tf"))
                print(f"{i:>2}. {c['symbol']} {c['tf']} {c['genome']['fam']} score {c['score']} "
                      f"{'live-ready' if ok else 'NOT live: ' + why}")
            return 0
        entry = dp.promote(ROOT, args.rank)
    except dp.PromoteError as e:
        print(f"refused: {e}")
        return 1
    print(f"promoted rank {args.rank} as DISABLED matrix cells in config/framework.json "
          f"(new-strategy gate passed on {len(entry['params']['candidate']['gate']['symbols'])} symbols) "
          f"(backup: config/framework.json.bak).\nNext: algolab validate, then enable it by hand.")
    print(json.dumps(entry["params"]["genome"], indent=2))
    return 0


def cmd_status(_) -> int:
    live = read_json("framework_last_cycle.json", {})          # the file the live cycle writes (audit L1)
    health = read_json("health.json", {})
    tokens = read_json("tokens.json", {})
    print(json.dumps({
        "kill_switch": kill_switch_on(),
        "live": {k: live.get(k) for k in ("ts", "may_trade", "reason", "equity", "open_positions", "error")},
        "health": health.get("healthy", "n/a (no VPS checks on this machine)"),
        "tokens": {"day": tokens.get("day"), "used": tokens.get("used"), "calls": tokens.get("calls"),
                   "cached": len(tokens.get("cache") or {})},
    }, indent=2, default=str))
    return 0


def cmd_kill(_) -> int:
    engage_kill("manual kill (algolab kill)")
    print("kill switch engaged. Trading stops at the next cycle.")
    return 0


def cmd_resume(_) -> int:
    f = STATE_DIR / "KILL"
    if f.exists():
        f.unlink()
        print("kill switch removed. Trading may resume at the next cycle.")
    else:
        print("kill switch was not set.")
    return 0


def cmd_optimize(args) -> int:
    """Search and gate the target strategy. Nothing changes unless --apply is given (and the gate passes)."""
    from algolab.optimize.autotune import run_autotune
    r = run_autotune(approve=bool(args.apply))
    print(json.dumps({"applied": r["applied"], "rolled_back": r["rolled_back"], "reasons": r["reasons"],
                      "holdout_uses": r["holdout_uses"], "candidate": r["candidate"]["params"],
                      "ml_threshold": r["candidate"]["ml_threshold"]}, indent=2, default=str))
    return 0


def cmd_sealed(args) -> int:
    """One-time test of the current settings on the sealed tail. Refuses to repeat unless --force."""
    from algolab.optimize.autotune import run_sealed_test
    r = run_sealed_test(force=bool(args.force))
    print(json.dumps({"passed": r["passed"], "reasons": r["reasons"], "already_run": r["already_run"],
                      "metrics": r.get("metrics")}, indent=2, default=str))
    return 0 if r["passed"] else 2


def env_path():
    return ROOT / ".env"


def cmd_secret(args) -> int:
    """`algolab secret set KEY`: reads the value with no echo and stores it encrypted in .env."""
    import getpass
    from algolab.ops import secrets as sec
    rest = list(args.rest or [])
    if len(rest) != 2 or rest[0] != "set":
        print(f"usage: algolab secret set KEY   (KEY one of: {', '.join(sec.SECRET_KEYS)})")
        return 2
    key = rest[1]
    if key not in sec.SECRET_KEYS:                    # refuse before asking for any value
        print(f"refused: {key} is not a secret key (secret keys: {', '.join(sec.SECRET_KEYS)})")
        return 2
    try:
        value = getpass.getpass(f"value for {key} (hidden): ")
        sec.store_secret(env_path(), key, value)
    except sec.SecretsError as e:
        print(f"refused: {e}")
        return 2
    print(f"stored {key} (encrypted) in .env")
    return 0


def cmd_owner(args) -> int:
    """`algolab owner status` shows the owner account. `algolab owner reset-password` sets a new password
    from this machine (the way back in when the password is lost and the 2FA reset cannot be used)."""
    import getpass
    from algolab.dashboard import owner
    action = args.rest[0] if args.rest else "status"
    if action == "status":
        print(owner.status())
        return 0
    if action == "reset-password":
        first = getpass.getpass("New owner password (12+ characters): ")
        if first != getpass.getpass("Repeat it: "):
            print("The two entries differ. Nothing changed.")
            return 1
        try:
            owner.set_password_on_this_machine(first)
        except owner.OwnerError as e:
            print(f"Nothing changed: {e}")
            return 1
        print("Owner password changed. Restart the dashboard to sign out any open browsers.")
        return 0
    print("usage: algolab owner status | reset-password")
    return 2


COMMANDS = {"doctor": cmd_doctor, "validate": cmd_validate, "dashboard": cmd_dashboard, "status": cmd_status,
            "kill": cmd_kill, "resume": cmd_resume, "select": cmd_select,
            "promote": cmd_promote, "optimize": cmd_optimize, "sealed": cmd_sealed,
            "secret": cmd_secret, "owner": cmd_owner}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="algolab", description="AlgoLab command line")
    parser.add_argument("command", choices=list(COMMANDS))
    parser.add_argument("--rank", type=int, default=0,
                        help="promote: candidate rank to add (disabled). Omit to list candidates")
    parser.add_argument("--symbol", default=None,
                        help="promote: new-symbol gate. Stage this config/symbols.json symbol as DISABLED cells")
    parser.add_argument("--apply", action="store_true",
                        help="select: write framework.json. optimize: apply an approved candidate (gate still applies)")
    parser.add_argument("rest", nargs="*", help="secret: set KEY")
    parser.add_argument("--force", action="store_true",
                        help="sealed: run again for the same settings (weakens the seal)")
    args = parser.parse_args(argv)
    return COMMANDS[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
