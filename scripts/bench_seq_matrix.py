#!/usr/bin/env python3
"""Rank every seq_* strategy against every symbol that has complete M1, M5 and M15 CSVs in data/.

  python scripts/bench_seq_matrix.py                       # all 5 seq_* x all complete symbols, 4 workers
  python scripts/bench_seq_matrix.py --workers 2 --out-dir /tmp/seq_matrix

Each (strategy, symbol) pair is one replay through backtest.validate.framework_replay, the same gate the
validator uses (real data, prop rules, invariant checks, 30-trade minimum, 1.20 profit factor). Each run is
addressed by its framework.json index, so the entry's own params are used.

Resumable: each completed row is appended and fsynced to reports/seq_matrix_cache.jsonl (--cache) the moment
its run finishes, so a Codespace suspend loses only the runs still in flight. A rerun skips every
(strategy, symbol) pair already in the cache and still ranks the cached rows with the new ones. Error rows are
not cached, so they are retried on the next run. To force a pair to rerun, delete its line from the cache.

Read-only with respect to the repo: config/framework.json is read, never written. reports/validation.json and
state/ are never written: run_e2e swaps the ops state folder to a temp dir per run, and each worker also points
the state folder at its own folder under the output directory. Results land in <out-dir>/results.json and
<out-dir>/results.csv (default /tmp/seq_matrix/). reports/ is gitignored.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

TIMEFRAMES = ("M1", "M5", "M15")
DEFAULT_OUT = Path("/tmp/seq_matrix")
DEFAULT_CACHE = REPO / "reports" / "seq_matrix_cache.jsonl"


def complete_symbols(data_dir: Path) -> list[str]:
    """Symbols with a non-empty {SYMBOL}_{TF}.csv for every timeframe in TIMEFRAMES."""
    found: dict[str, set[str]] = {}
    for p in data_dir.glob("*_*.csv"):
        sym, _, tf = p.stem.rpartition("_")
        if tf in TIMEFRAMES and p.stat().st_size > 0:
            found.setdefault(sym, set()).add(tf)
    return sorted(s for s, tfs in found.items() if set(TIMEFRAMES) <= tfs)


def seq_entries(fw: dict) -> list[tuple[int, str]]:
    """(framework.json index, type) for every seq_* entry, looked up by type, never hard-coded."""
    from algolab.backtest.validate import SEQ_TYPES
    out = []
    for idx, entry in enumerate(fw["strategies"]):
        if entry["type"] in SEQ_TYPES:
            out.append((idx, entry["type"]))
    missing = sorted(set(SEQ_TYPES) - {t for _, t in out})
    if missing:
        raise SystemExit(f"framework.json has no entry for: {missing}")
    return out


def load_cache(path: Path) -> dict[tuple[str, str], dict]:
    """Completed rows keyed by (strategy, symbol). A later line for the same pair wins."""
    rows: dict[tuple[str, str], dict] = {}
    if not path.exists():
        return rows
    bad = 0
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            try:
                row = json.loads(line)
                rows[(row["strategy"], row["symbol"])] = row
            except (json.JSONDecodeError, KeyError, TypeError):
                bad += 1
    if bad:
        print(f"warning: skipped {bad} unreadable line(s) in {path} (partial write from an interrupted run?)",
              file=sys.stderr)
    return rows


def append_cache(path: Path, row: dict) -> None:
    """Append one row as a JSON line and fsync it, so the row survives a suspend or crash right after."""
    path.parent.mkdir(parents=True, exist_ok=True)
    prefix = ""
    if path.exists() and path.stat().st_size > 0:
        with path.open("rb") as fh:
            fh.seek(-1, os.SEEK_END)
            if fh.read(1) != b"\n":            # a partial last line must not swallow this row
                prefix = "\n"
    with path.open("a", encoding="utf-8") as fh:
        fh.write(prefix + json.dumps(row, default=str) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def _run_one(job: tuple[int, str, str, str]) -> dict:
    """Worker: one framework_replay on one symbol. Runs in its own process."""
    idx, strategy, symbol, state_dir = job
    from algolab.backtest import validate
    from algolab.ops import state as ops_state
    ops_state.STATE_DIR = Path(state_dir)     # private folder; run_e2e swaps in its own temp dir anyway
    t0 = time.perf_counter()
    try:
        res = validate.framework_replay({}, symbols=[symbol], only_strategy=idx)
    except Exception as exc:                 # one bad pair must not stop the matrix
        return {"strategy": strategy, "index": idx, "symbol": symbol, "error": f"{type(exc).__name__}: {exc}",
                "trades": 0, "net": 0.0, "profit_factor": None, "passed": False, "reasons": [],
                "seconds": round(time.perf_counter() - t0, 2)}
    return {"strategy": strategy, "index": idx, "symbol": symbol, "error": None,
            "trades": res["trades"], "net": res["net"], "profit_factor": res["profit_factor"],
            "passed": res["passed"], "reasons": res["reasons"], "data": res.get("data"),
            "seconds": round(time.perf_counter() - t0, 2)}


def _sort_key(row: dict) -> tuple:
    pf = row["profit_factor"]
    return (row["error"] is None, pf is not None, pf if pf is not None else 0.0, row["net"] or 0.0)


def _annotate(row: dict, min_trades: int, min_pf: float) -> dict:
    row["trades_gate"] = row["trades"] >= min_trades
    row["pf_gate"] = row["profit_factor"] is not None and row["profit_factor"] >= min_pf
    return row


def _print_table(rows: list[dict], top_n: int, min_trades: int, min_pf: float) -> None:
    def cell(v, fmt="{}"):
        return "-" if v is None else fmt.format(v)

    header = f"{'#':>3}  {'strategy':<24}{'symbol':<8}{'trades':>7}  {'>=' + str(min_trades):<6}{'net':>12}" \
             f"{'PF':>9}  {'>=' + f'{min_pf:.2f}':<7}  note"
    print(header)
    print("-" * len(header))
    for rank, r in enumerate(rows, 1):
        mark = "*" if rank <= top_n else " "
        if r["error"]:
            note = "ERROR " + r["error"]
        else:
            note = "; ".join(r["reasons"]) if not r["passed"] else "passed"
            if r.get("net") is None:
                note += " [seeded: net not recorded]"
        print(f"{rank:>3}{mark} {r['strategy']:<24}{r['symbol']:<8}{r['trades']:>7}  "
              f"{'yes' if r['trades_gate'] else 'NO':<6}{cell(r['net'], '{:,.2f}'):>12}"
              f"{cell(r['profit_factor'], '{:.3f}'):>9}  "
              f"{'yes' if r['pf_gate'] else 'NO':<7}  {note[:110]}")
    print()
    print(f"TOP {top_n} (Strategy + Symbol) by profit factor, then net PnL  (* marks the top {top_n}):")
    for rank, r in enumerate(rows[:top_n], 1):
        gate = "passes both gates" if r["trades_gate"] and r["pf_gate"] else "fails a gate"
        print(f"  {rank}. {r['strategy']} + {r['symbol']}: PF {cell(r['profit_factor'], '{:.3f}')}, "
              f"net {cell(r['net'], '{:,.2f}')}, trades {r['trades']} ({gate})")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", default=str(REPO / "data"))
    ap.add_argument("--out-dir", default=str(DEFAULT_OUT))
    ap.add_argument("--cache", default=str(DEFAULT_CACHE),
                    help="append-only JSONL of completed rows; pairs already in it are not rerun")
    ap.add_argument("--workers", type=int, default=min(4, os.cpu_count() or 1))
    ap.add_argument("--top", type=int, default=5)
    args = ap.parse_args(argv)

    from algolab.backtest.validate import REPLAY_DEFAULTS

    min_trades = int(REPLAY_DEFAULTS["framework_min_trades"])
    min_pf = float(REPLAY_DEFAULTS["framework_min_profit_factor"])
    fw = json.loads((REPO / "config" / "framework.json").read_text(encoding="utf-8"))
    strategies = seq_entries(fw)
    symbols = complete_symbols(Path(args.data_dir))
    if not symbols:
        raise SystemExit(f"no symbol in {args.data_dir} has complete {'/'.join(TIMEFRAMES)} CSVs")

    cache_path = Path(args.cache)
    cached = load_cache(cache_path)
    out = Path(args.out_dir)
    done_rows: list[dict] = []
    jobs = []
    for idx, strategy in strategies:
        for symbol in symbols:
            if (strategy, symbol) in cached:
                done_rows.append(cached[(strategy, symbol)])
                continue
            state_dir = out / "work" / f"{strategy}__{symbol}" / "state"
            state_dir.mkdir(parents=True, exist_ok=True)
            jobs.append((idx, strategy, symbol, str(state_dir)))

    total = len(strategies) * len(symbols)
    print(f"{len(strategies)} seq strategies x {len(symbols)} symbols = {total} pairs: {len(done_rows)} already "
          f"in {cache_path}, {len(jobs)} to run on {args.workers} workers. Symbols: {', '.join(symbols)}")
    print(f"Gate: >= {min_trades} trades, profit factor >= {min_pf:.2f}. Output: {out}")
    t0 = time.perf_counter()
    new_rows: list[dict] = []
    if jobs:
        with ProcessPoolExecutor(max_workers=args.workers) as pool:
            futures = [pool.submit(_run_one, j) for j in jobs]
            for n, fut in enumerate(as_completed(futures), 1):
                r = fut.result()
                new_rows.append(r)
                if r["error"] is None:
                    append_cache(cache_path, r)      # saved before anything else can interrupt the run
                status = "ERROR" if r["error"] else f"{r['trades']} trades, PF {r['profit_factor']}"
                print(f"  [{n:>2}/{len(jobs)}] {r['strategy']} + {r['symbol']}: {status} ({r['seconds']}s)",
                      flush=True)

    rows = [_annotate(r, min_trades, min_pf) for r in done_rows + new_rows]
    rows.sort(key=_sort_key, reverse=True)
    print(f"\nFinished {len(new_rows)} new run(s) in {time.perf_counter() - t0:.1f}s\n")
    _print_table(rows, args.top, min_trades, min_pf)

    out.mkdir(parents=True, exist_ok=True)
    payload = {"gate": {"min_trades": min_trades, "min_profit_factor": min_pf},
               "symbols": symbols, "strategies": [t for _, t in strategies],
               "ranked": rows, "top": rows[:args.top]}
    (out / "results.json").write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    fields = ["rank", "strategy", "index", "symbol", "trades", "net", "profit_factor", "trades_gate", "pf_gate",
              "passed", "error", "seconds", "reasons"]
    with (out / "results.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        for rank, r in enumerate(rows, 1):
            w.writerow({**{k: r.get(k) for k in fields if k not in ("rank", "reasons")}, "rank": rank,
                        "reasons": " | ".join(r["reasons"])})
    print(f"\nSaved {out / 'results.json'} and {out / 'results.csv'}; cache: {cache_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
