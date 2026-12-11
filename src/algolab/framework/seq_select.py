"""Rank the seq_* strategies over symbols and 3-layer timeframes, on the VALIDATION slice only, then stage the best
as DISABLED keyed entries in config/framework.json.

- Every candidate replay goes through e2e.run_e2e, the same engine `algolab validate` uses, on a window of the
  file (settings: seq_select.window, the 60-80 % band of the work part, so the sealed last 10 % is never read).
- A candidate passes when it has enough trades, positive net, profit factor at or above the threshold, and clean
  invariant checks. Items that fail are not staged; if fewer than top_symbols pass, fewer are staged.
- Staged entries are "enabled": false and carry a top-level "symbol". They run only after `algolab validate`
  and a person enables them.
"""
from __future__ import annotations

import json
import math
import os
import shutil
from pathlib import Path

from algolab.framework import e2e
from algolab.framework.timeframe import TimeFrame

SEQ_TYPES = ("seq_engulfing", "seq_engulfing_fail", "seq_ocl", "seq_ocl_sell_fail_top", "seq_ocl_sell_fail_bottom")
TF_NAMES = ("M1", "M5", "M15", "H1", "H4")


class SelectError(Exception):
    """Selection or staging refused. The message is safe to show."""


def settings(root: Path) -> dict:
    try:
        block = json.loads((Path(root) / "config" / "autotune.json").read_text(encoding="utf-8")).get("seq_select")
    except (OSError, json.JSONDecodeError) as e:
        raise SelectError(f"config/autotune.json unreadable: {e}") from e
    if not isinstance(block, dict):
        raise SelectError("config/autotune.json has no seq_select block")
    try:
        s = {"window": (float(block["window"][0]), float(block["window"][1])),
             "combos": [tuple(str(x).upper() for x in c) for c in block["combos"]],
             "top_symbols": int(block["top_symbols"]), "min_trades": int(block["min_trades"]),
             "min_profit_factor": float(block["min_profit_factor"]), "seed": int(block["seed"])}
    except (KeyError, TypeError, ValueError, IndexError) as e:
        raise SelectError(f"seq_select block is incomplete or invalid: {e}") from e
    lo, hi = s["window"]
    if not (0.0 <= lo < hi <= 0.9):
        raise SelectError("seq_select.window must be 0 <= start < end <= 0.9 (the last 10 % is sealed)")
    for first, second, third in s["combos"]:
        # Owner rule: MTF > HTF > LTF by bar length. Each combo is listed highest first, so the three
        # timeframes must strictly descend left to right.
        if not (TimeFrame(first).seconds > TimeFrame(second).seconds > TimeFrame(third).seconds):
            raise SelectError(f"combo {first}/{second}/{third}: must be listed highest first (mtf > htf > ltf)")
    return s


def symbols_with_all_data(data_dir: Path, combos) -> list[str]:
    """Symbols that have a CSV for every timeframe named in any combo, found from the file names."""
    needed = {tf for c in combos for tf in c}
    found: dict[str, set[str]] = {}
    for p in Path(data_dir).glob("*_*.csv"):
        sym, _, tf = p.stem.rpartition("_")
        if tf.upper() in needed:
            found.setdefault(sym.upper(), set()).add(tf.upper())
    return sorted(s for s, tfs in found.items() if tfs >= needed)


def score(root: Path, base: dict, kind: str, symbol: str, combo: tuple, st: dict) -> dict:
    """One candidate: a single seq_* entry on one symbol and one combo, replayed on the validation window."""
    mtf, htf, ltf = combo          # listed highest first: MTF > HTF > LTF (owner rule)
    data_dir = Path(root) / "data"
    tfs = tuple(sorted({htf, mtf, ltf}, key=lambda t: TimeFrame(t).seconds))     # finest first
    entry = {"type": kind, "enabled": True, "params": {"htf": htf, "mtf": mtf, "ltf": ltf, "atr_period": 14}}
    cfg = {**base, "enabled": True, "strategies": [entry], "timeframe": ltf}
    try:
        window = e2e.build_window([symbol], 6000, st["seed"], data_dir, 1.0, tfs, window=st["window"])
        rep = e2e.run_e2e([symbol], seed=st["seed"], data_dir=data_dir, prop_enabled=False,
                          framework_cfg=cfg, strategy_types=(kind,), prebuilt=window)
    except Exception as e:                    # a candidate that cannot be replayed is not staged
        return {"error": f"{type(e).__name__}: {e}"}
    pnls = [float(t["pnl"]) for t in rep["trade_log"]]
    gains, losses = sum(x for x in pnls if x > 0), -sum(x for x in pnls if x <= 0)
    pf = round(gains / losses, 3) if losses > 0 else (math.inf if gains > 0 else None)
    checks_ok = all(c["ok"] for c in rep["checks"])
    win_pct = round(100.0 * sum(1 for x in pnls if x > 0) / len(pnls), 1) if pnls else None
    return {"trades": len(pnls), "net": round(sum(pnls), 2), "pf": pf, "win_pct": win_pct, "checks_ok": checks_ok}


def passes(res: dict, st: dict) -> bool:
    if not res or "error" in res or not res.get("checks_ok"):
        return False
    if res["trades"] < st["min_trades"] or res["net"] <= 0:
        return False
    return res["pf"] is not None and res["pf"] >= st["min_profit_factor"]


def select(results: dict, st: dict) -> dict:
    """results: {(kind, symbol, combo): score dict}. Per strategy, rank symbols by their best passing combo's profit
    factor and keep the top_symbols. Returns {kind: [{symbol, combo, res}, ...]} in rank order."""
    out = {}
    for kind in SEQ_TYPES:
        best = {}
        for (k, sym, combo), res in results.items():
            if k != kind or not passes(res, st):
                continue
            pf = res["pf"] if res["pf"] is not None else math.inf
            if sym not in best or (pf, res["net"]) > (best[sym]["pf_rank"], best[sym]["res"]["net"]):
                best[sym] = {"symbol": sym, "combo": combo, "res": res, "pf_rank": pf}
        ranked = sorted(best.values(), key=lambda r: (r["pf_rank"], r["res"]["net"]), reverse=True)
        out[kind] = ranked[: st["top_symbols"]]
    return out


def entries_for(chosen: dict, st: dict) -> list[dict]:
    """The DISABLED keyed entries to stage: one per (strategy, selected symbol)."""
    out = []
    for kind, rows in chosen.items():
        for r in rows:
            mtf, htf, ltf = r["combo"]     # listed highest first: MTF > HTF > LTF (owner rule)
            res = r["res"]
            out.append({"type": kind, "enabled": False, "symbol": r["symbol"],
                        "reason": (f"seq_select on the validation slice {st['window'][0]:.2f}-{st['window'][1]:.2f}: "
                                   f"{res['trades']} trades, PF {res['pf']}, net {res['net']}. Disabled until "
                                   f"algolab validate passes and a person enables it."),
                        "params": {"htf": htf, "mtf": mtf, "ltf": ltf, "atr_period": 14}})
    return out


def stage(root: Path, entries: list[dict]) -> list[dict]:
    """Append entries to framework.json, skipping any (type, symbol) already present. Backup, then atomic replace."""
    fw_path = Path(root) / "config" / "framework.json"
    fw = json.loads(fw_path.read_text(encoding="utf-8"))
    have = {(e.get("type"), str(e.get("symbol") or "").upper()) for e in fw.get("strategies", [])}
    added = []
    for e in entries:
        key = (e["type"], e["symbol"].upper())
        if key in have:
            continue
        fw.setdefault("strategies", []).append(e)
        have.add(key)
        added.append(e)
    if added:
        shutil.copy2(fw_path, fw_path.with_suffix(".json.bak"))
        tmp = fw_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(fw, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, fw_path)
    return added


def run(root: Path, stage_entries: bool = False) -> dict:
    root = Path(root)
    st = settings(root)
    base = json.loads((root / "config" / "framework.json").read_text(encoding="utf-8"))
    symbols = symbols_with_all_data(root / "data", st["combos"])
    if not symbols:
        raise SelectError("no symbol has a CSV for every timeframe in the combos")
    results = {}
    for kind in SEQ_TYPES:
        for sym in symbols:
            for combo in st["combos"]:
                results[(kind, sym, combo)] = score(root, base, kind, sym, combo, st)
    chosen = select(results, st)
    entries = entries_for(chosen, st)
    added = stage(root, entries) if stage_entries else []
    return {"symbols": symbols, "chosen": chosen, "entries": entries, "staged": added, "results": results}


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="python -m algolab.framework.seq_select")
    ap.add_argument("--root", default=None)
    ap.add_argument("--stage", action="store_true", help="write the chosen entries (disabled) to framework.json")
    a = ap.parse_args(argv)
    root = Path(a.root) if a.root else Path(__file__).resolve().parents[3]
    r = run(root, stage_entries=a.stage)
    for kind, rows in r["chosen"].items():
        for row in rows:
            res = row["res"]
            print(f"{kind:24s} {row['symbol']:8s} {'/'.join(row['combo']):14s} trades {res['trades']:4d} "
                  f"pf {res['pf']} net {res['net']}")
    print(f"staged {len(r['staged'])} of {len(r['entries'])} entries" if a.stage else "dry run: nothing written")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
