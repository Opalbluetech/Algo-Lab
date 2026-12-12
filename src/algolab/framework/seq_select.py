"""Rank the seq_* strategies over symbols and 3-layer timeframes, on the VALIDATION slice only, then stage the best
as DISABLED keyed entries in config/framework.json.

- Every candidate replay goes through e2e.run_e2e, the same engine `algolab validate` uses, on a window of the
  file (settings: seq_select.window, the 60-80 % band of the work part, so the sealed last 10 % is never read).
- A candidate passes when it has enough trades, positive net, profit factor at or above the threshold, and clean
  invariant checks. Items that fail are not staged; if fewer than top_symbols pass, fewer are staged.
- Staged entries are "enabled": false and carry a top-level "symbol". They run only after `algolab validate`
  and a person enables them.
- Every run can be saved to state/seq_select_results.json: every (strategy, symbol, triple) result with its
  pass/fail reason, for the dashboard. A run saves results only; it never writes framework.json.
"""
from __future__ import annotations

import argparse
import copy
import json
from collections import Counter
import math
import os
import shutil
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from algolab.framework import e2e
from algolab.framework.strategies.seq import funnel as F
from algolab.framework.timeframe import TimeFrame

SEQ_TYPES = ("seq_engulfing", "seq_engulfing_fail", "seq_ocl", "seq_ocl_sell_fail_top", "seq_ocl_sell_fail_bottom")
TF_NAMES = ("M1", "M5", "M15", "M30", "H1", "H4")
RESULTS_FILE = "seq_select_results.json"


class SelectError(Exception):
    """Selection or staging refused. The message is safe to show."""


def check_combos(combos) -> list[tuple[str, str, str]]:
    """Normalise and check (htf, mtf, ltf) triples. The ltf must be the lowest timeframe of the three. Seq layers
    are roles, so htf and mtf may come in either order (the existing M5/M15/M1 set has htf below mtf)."""
    out = []
    for c in combos:
        try:
            htf, mtf, ltf = (str(x).strip().upper() for x in c)
        except (TypeError, ValueError) as e:
            raise SelectError(f"combo {c!r} must be HTF, MTF and LTF") from e
        for tf in (htf, mtf, ltf):
            if tf not in TF_NAMES:
                raise SelectError(f"unknown timeframe {tf!r}; choose from {', '.join(TF_NAMES)}")
        if not (TimeFrame(ltf).seconds < TimeFrame(htf).seconds and TimeFrame(ltf).seconds < TimeFrame(mtf).seconds):
            raise SelectError(f"combo {htf}/{mtf}/{ltf}: ltf must be the lowest timeframe")
        out.append((htf, mtf, ltf))
    if not out:
        raise SelectError("no timeframe triple given")
    return out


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
    s["combos"] = check_combos(s["combos"])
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


def _tfs(combo: tuple) -> tuple:
    return tuple(sorted(set(combo), key=lambda t: TimeFrame(t).seconds))     # finest first


def _window(data_dir: Path, symbol: str, tfs: tuple, st: dict, windows: dict | None):
    """The validation window for (symbol, tfs). With a cache dict, the CSVs are parsed once per key and every replay
    gets its own deep copy, so nothing one replay does can reach the next. Without a cache it is built fresh."""
    if windows is None:
        return e2e.build_window([symbol], 6000, st["seed"], data_dir, 1.0, tfs, window=st["window"])
    key = (str(data_dir), symbol, tfs, st["seed"], tuple(st["window"]))
    if key not in windows:
        windows[key] = e2e.build_window([symbol], 6000, st["seed"], data_dir, 1.0, tfs, window=st["window"])
    return copy.deepcopy(windows[key])


def score(root: Path, base: dict, kind: str, symbol: str, combo: tuple, st: dict, windows: dict | None = None) -> dict:
    """One candidate: a single seq_* entry on one symbol and one combo, replayed on the validation window.
    `windows` is an optional per-run cache of built windows; the result is the same with or without it."""
    htf, mtf, ltf = combo
    data_dir = Path(root) / "data"
    tfs = _tfs(combo)
    entry = {"type": kind, "enabled": True, "params": {"htf": htf, "mtf": mtf, "ltf": ltf, "atr_period": 14}}
    cfg = {**base, "enabled": True, "strategies": [entry], "timeframe": ltf}
    try:
        window = _window(data_dir, symbol, tfs, st, windows)
        with F.collect() as gate_counts:
            rep = e2e.run_e2e([symbol], seed=st["seed"], data_dir=data_dir, prop_enabled=False,
                              framework_cfg=cfg, strategy_types=(kind,), prebuilt=window)
    except Exception as e:                    # a candidate that cannot be replayed is not staged
        return {"error": f"{type(e).__name__}: {e}"}
    pnls = [float(t["pnl"]) for t in rep["trade_log"]]
    gains, losses = sum(x for x in pnls if x > 0), -sum(x for x in pnls if x <= 0)
    pf = round(gains / losses, 3) if losses > 0 else (math.inf if gains > 0 else None)
    checks_ok = all(c["ok"] for c in rep["checks"])
    win_pct = round(100.0 * sum(1 for x in pnls if x > 0) / len(pnls), 1) if pnls else None
    return {"trades": len(pnls), "net": round(sum(pnls), 2), "pf": pf, "win_pct": win_pct, "checks_ok": checks_ok,
            "funnel": gate_counts.as_dict()}


def funnel_totals(results: dict) -> dict:
    """Per strategy, the gate counts and block reasons summed over every symbol and combo of a run. Each gate's
    `dropped` is how many bars reached the previous gate and did not pass this one."""
    sums: dict = {}
    for (kind, _sym, _combo), res in results.items():
        f = res.get("funnel") if isinstance(res, dict) else None
        if not f:
            continue
        agg = sums.setdefault(kind, {"gates": Counter(), "blocks": Counter()})
        agg["gates"].update(f["gates"])
        agg["blocks"].update(f["blocks"])
    out = {}
    for kind in SEQ_TYPES:
        if kind not in sums:
            continue
        gates = {g: int(sums[kind]["gates"].get(g, 0)) for g in F.GATES}
        prev = None
        steps = {}
        for g in F.GATES:
            steps[g] = {"count": gates[g], "dropped": None if prev is None else max(prev - gates[g], 0)}
            prev = gates[g]
        out[kind] = {"gates": steps, "blocks": dict(sums[kind]["blocks"].most_common())}
    return out


def format_funnel(totals: dict) -> list[str]:
    """Text lines: one block per strategy, each gate's count and drop from the gate before it, then the top blocks."""
    lines = []
    for kind, t in totals.items():
        lines.append(f"{kind}:")
        for g, s in t["gates"].items():
            drop = "" if s["dropped"] is None else f"  (-{s['dropped']})"
            lines.append(f"  {g:18s} {s['count']:>8d}{drop}")
        top = ", ".join(f"{r} {n}" for r, n in list(t["blocks"].items())[:4]) or "none"
        lines.append(f"  top blocks: {top}")
    return lines


_WORKER_WINDOWS: dict = {}


def _init_worker() -> None:
    """Each pool worker starts with an empty window cache. The pool lives for one run, so no data outlives it."""
    global _WORKER_WINDOWS
    _WORKER_WINDOWS = {}


def _score_in_worker(args: tuple) -> dict:
    root, base, kind, symbol, combo, st = args
    return score(root, base, kind, symbol, combo, st, windows=_WORKER_WINDOWS)


def why_not(res: dict, st: dict) -> str | None:
    """The reason a candidate does not pass, or None when it passes. The single source of the pass rule."""
    if not res:
        return "no result"
    if "error" in res:
        return f"replay failed: {res['error']}"
    if not res.get("checks_ok"):
        return "invariant checks failed"
    if res["trades"] < st["min_trades"]:
        return f"{res['trades']} trades < {st['min_trades']}"
    if res["net"] <= 0:
        return "net <= 0"
    if res["pf"] is None:
        return "profit factor undefined"
    if res["pf"] < st["min_profit_factor"]:
        return f"pf {res['pf']} < {st['min_profit_factor']}"
    return None


def passes(res: dict, st: dict) -> bool:
    return why_not(res, st) is None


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
            htf, mtf, ltf = r["combo"]
            res = r["res"]
            out.append({"type": kind, "enabled": False, "symbol": r["symbol"],
                        "reason": (f"seq_select on the validation slice {st['window'][0]:.2f}-{st['window'][1]:.2f}: "
                                   f"{res['trades']} trades, PF {res['pf']}, net {res['net']}. Disabled until "
                                   f"algolab validate passes and a person enables it."),
                        "params": {"htf": htf, "mtf": mtf, "ltf": ltf, "atr_period": 14}})
    return out


def _write_framework(fw_path: Path, fw: dict) -> None:
    if fw_path.exists():
        shutil.copy2(fw_path, fw_path.with_suffix(".json.bak"))
    tmp = fw_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(fw, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, fw_path)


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
        _write_framework(fw_path, fw)
    return added


def _triple_key(e: dict) -> tuple:
    p = e.get("params") or {}
    return (p.get("htf"), p.get("mtf"), p.get("ltf"))


def find_entry(root: Path, strategy: str, symbol: str, htf: str, mtf: str, ltf: str) -> int | None:
    """Index of the framework entry for (strategy, symbol, triple), or None. Read-only."""
    fw = json.loads((Path(root) / "config" / "framework.json").read_text(encoding="utf-8"))
    sym = str(symbol).strip().upper()
    for i, e in enumerate(fw.get("strategies", [])):
        if e.get("type") == strategy and str(e.get("symbol") or "").upper() == sym and _triple_key(e) == (htf, mtf, ltf):
            return i
    return None


def find_or_stage(root: Path, strategy: str, symbol: str, htf: str, mtf: str, ltf: str) -> int:
    """Index of the entry for (strategy, symbol, triple), staging it DISABLED when it is missing. Refuses when the
    same strategy and symbol is already staged with another triple: stage() keys on (type, symbol), so it would
    not add a second one, and the wrong entry could be validated."""
    idx = find_entry(root, strategy, symbol, htf, mtf, ltf)
    if idx is not None:
        return idx
    sym = str(symbol).strip().upper()
    fw = json.loads((Path(root) / "config" / "framework.json").read_text(encoding="utf-8"))
    other = [i for i, e in enumerate(fw.get("strategies", []))
             if e.get("type") == strategy and str(e.get("symbol") or "").upper() == sym]
    if other:
        raise SelectError(f"{strategy} on {sym} is already in framework.json with another triple (entries {other}). "
                          f"Remove or disable it first.")
    entry = {"type": strategy, "enabled": False, "symbol": sym,
             "reason": "staged from the Seq select tab. Disabled until validated and enabled by a person.",
             "params": {"htf": htf, "mtf": mtf, "ltf": ltf, "atr_period": 14}}
    fw.setdefault("strategies", []).append(entry)
    _write_framework(Path(root) / "config" / "framework.json", fw)
    return len(fw["strategies"]) - 1


def result_rows(results: dict, chosen: dict, st: dict) -> list[dict]:
    """One row per (strategy, symbol, triple): the numbers, whether it passed, why not, and whether it was chosen."""
    picked = {(kind, r["symbol"], tuple(r["combo"])) for kind, rows in chosen.items() for r in rows}
    order = {k: i for i, k in enumerate(SEQ_TYPES)}
    out = []
    for (kind, sym, combo) in sorted(results, key=lambda k: (order.get(k[0], 99), k[1], k[2])):
        res = results[(kind, sym, combo)]
        htf, mtf, ltf = combo
        pf = res.get("pf") if isinstance(res, dict) else None
        pf_inf = isinstance(pf, float) and math.isinf(pf)
        out.append({"strategy": kind, "symbol": sym, "htf": htf, "mtf": mtf, "ltf": ltf,
                    "trades": res.get("trades"), "net": res.get("net"),
                    "pf": None if pf_inf else pf, "pf_inf": pf_inf, "checks_ok": res.get("checks_ok"),
                    "passed": passes(res, st), "reason": why_not(res, st),
                    "chosen": (kind, sym, combo) in picked})
    return out


def _atomic_json(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def save_results(root: Path, out: dict) -> Path:
    """Write the run to state/seq_select_results.json (overwrites the last run). Results only: no config change."""
    st = out["settings"]
    doc = {"generated_at": datetime.now(timezone.utc).isoformat(),
           "settings": {"window": list(st["window"]), "min_trades": st["min_trades"],
                        "min_profit_factor": st["min_profit_factor"], "top_symbols": st["top_symbols"],
                        "combos": [list(c) for c in st["combos"]]},
           "symbols": out["symbols"], "strategies": out.get("strategies", list(SEQ_TYPES)),
           "rows": result_rows(out["results"], out["chosen"], st),
           "funnel": out.get("funnel", {})}
    path = Path(root) / "state" / RESULTS_FILE
    _atomic_json(path, doc)
    return path


def run(root: Path, stage_entries: bool = False, symbols=None, strategies=None, combos=None,
        save: bool = False, workers: int | None = None) -> dict:
    root = Path(root)
    st = settings(root)
    if combos is not None:
        st = {**st, "combos": check_combos(combos)}
    kinds = list(SEQ_TYPES) if not strategies else [k for k in SEQ_TYPES if k in set(strategies)]
    unknown = sorted(set(strategies or []) - set(SEQ_TYPES))
    if unknown:
        raise SelectError(f"unknown strategy: {', '.join(unknown)}")
    base = json.loads((root / "config" / "framework.json").read_text(encoding="utf-8"))
    syms = symbols_with_all_data(root / "data", st["combos"])
    if not syms:
        raise SelectError("no symbol has a CSV for every timeframe in the combos")
    if symbols is not None:
        want = [str(s).strip().upper() for s in symbols]
        missing = [s for s in want if s not in syms]
        if missing:
            raise SelectError(f"no CSV data for every timeframe of: {', '.join(missing)}")
        syms = want
    keys = [(kind, sym, combo) for kind in kinds for sym in syms for combo in st["combos"]]
    # Replays are independent. Run them in a process pool, grouped by (symbol, timeframes) so a worker reuses the
    # window it has already parsed. Results are stored back in the original key order.
    order = sorted(keys, key=lambda k: (k[1], _tfs(k[2])))
    n = max(1, min(workers or os.cpu_count() or 1, len(order)))
    if n == 1:
        windows: dict = {}
        scored = {k: score(root, base, *k, st, windows=windows) for k in order}
    else:
        jobs = [(root, base, kind, sym, combo, st) for kind, sym, combo in order]
        with ProcessPoolExecutor(max_workers=n, initializer=_init_worker) as pool:
            scored = dict(zip(order, pool.map(_score_in_worker, jobs, chunksize=1)))
    results = {k: scored[k] for k in keys}
    chosen = {k: v for k, v in select(results, st).items() if k in kinds}
    entries = entries_for(chosen, st)
    added = stage(root, entries) if stage_entries else []
    out = {"symbols": syms, "strategies": kinds, "chosen": chosen, "entries": entries, "staged": added,
           "results": results, "settings": st, "funnel": funnel_totals(results)}
    if save:
        save_results(root, out)
    return out


def _parse_list(text: str | None) -> list[str] | None:
    if text is None:
        return None
    return [x.strip() for x in text.split(",") if x.strip()]


def _parse_combos(text: str | None):
    if text is None:
        return None
    out = []
    for part in _parse_list(text) or []:
        bits = part.split("/")
        if len(bits) != 3:
            raise SelectError(f"combo {part!r} must look like H4/H1/M15")
        out.append(tuple(bits))
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m algolab.framework.seq_select")
    ap.add_argument("--root", default=None)
    ap.add_argument("--stage", action="store_true", help="write the chosen entries (disabled) to framework.json")
    ap.add_argument("--save", action="store_true", help="save every result to state/seq_select_results.json")
    ap.add_argument("--symbols", default=None, help="comma list, e.g. EURUSD,GBPUSD (default: all with data)")
    ap.add_argument("--strategies", default=None, help="comma list of seq_* types (default: all)")
    ap.add_argument("--combos", default=None, help="comma list of HTF/MTF/LTF, e.g. H4/H1/M15,H1/M15/M5")
    ap.add_argument("--workers", type=int, default=None, help="replay processes (default: os.cpu_count())")
    a = ap.parse_args(argv)
    root = Path(a.root) if a.root else Path(__file__).resolve().parents[3]
    try:
        r = run(root, stage_entries=a.stage, symbols=_parse_list(a.symbols),
                strategies=_parse_list(a.strategies), combos=_parse_combos(a.combos), save=a.save,
                workers=a.workers)
    except SelectError as e:
        print(f"refused: {e}")
        return 2
    for kind, rows in r["chosen"].items():
        for row in rows:
            res = row["res"]
            print(f"{kind:24s} {row['symbol']:8s} {'/'.join(row['combo']):14s} trades {res['trades']:4d} "
                  f"pf {res['pf']} net {res['net']}")
    for line in format_funnel(r["funnel"]):
        print(line)
    print(f"staged {len(r['staged'])} of {len(r['entries'])} entries" if a.stage else "dry run: nothing written")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
