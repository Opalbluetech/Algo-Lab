"""Promote a discovery candidate into config/framework.json as a DISABLED "discovered" entry.

Used by `algolab promote` (CLI) and the dashboard button. Both are human actions.

What promotion does:
  - Reads reports/discovery.json (written by discovery_factory). Never runs the search.
  - Refuses candidates the live bot cannot run as written (see discovery_factory.live_compatible).
  - New Strategy Gate: replays the candidate on every active matrix symbol (validation slice). It stages nothing
    unless enough symbols pass (matrix_gate.min_share, default 100%).
  - Stages one "enabled": false cell per symbol (framework/matrix.py), backing up framework.json first.
  - Refuses a genome that is already in framework.json.
  - New Symbol Gate (promote_symbol): stages a symbol from config/symbols.json the same way, but only if it passes
    every active strategy row (matrix_gate.symbol_min_share).

What it does NOT do:
  - It never sets "enabled": true. The strategy trades only after the validation gate passes
    (`algolab validate`) and a person turns it on.
  - It never touches the framework's top-level "enabled" flag or any other strategy.
"""
from __future__ import annotations

import json
import math
import os
import shutil
from pathlib import Path

from algolab import discovery_factory as df_mod
from algolab.framework import matrix

COUNT_BARS = 400          # history the live strategy sees each cycle (>= MIN_BARS in discovered.py)


class PromoteError(Exception):
    """Promotion refused. The message is safe to show to the person."""


def _load_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as e:
        raise PromoteError(f"missing file: {path}") from e
    except json.JSONDecodeError as e:
        raise PromoteError(f"invalid JSON in {path}: {e}") from e


def list_candidates(root: Path) -> list[dict]:
    rep = _load_json(root / "reports" / "discovery.json")
    return list(rep.get("candidates") or [])


# ---- Cross-matrix gates (docs/DISCOVERY_MATRIX_PLAN.md section 5) -------------------------------------
# The gates replay on the VALIDATION slice of each symbol's CSV. They do not touch the sealed hold-out, so they
# never spend a hold-out use. A pass here is a screen only: `algolab validate` still decides what can trade.
GATE_SLICE = "val"
SYMBOLS_FILE = "symbols.json"        # broker offer list written by scripts/export_symbols.py (Windows)


def gate_settings(root: Path) -> dict:
    """Thresholds from config/autotune.json "matrix_gate". Missing or out-of-range values refuse, never default."""
    block = (_load_json(Path(root) / "config" / "autotune.json") or {}).get("matrix_gate")
    if not isinstance(block, dict):
        raise PromoteError("config/autotune.json has no matrix_gate block")
    try:
        s = {"min_share": float(block["min_share"]), "symbol_min_share": float(block["symbol_min_share"]),
             "min_trades": int(block["min_trades"]), "min_pf": float(block["min_pf"])}
    except (KeyError, TypeError, ValueError) as e:
        raise PromoteError(f"matrix_gate block is incomplete or not numeric: {e}") from e
    for k in ("min_share", "symbol_min_share"):
        if not 0.0 < s[k] <= 1.0:
            raise PromoteError(f"matrix_gate.{k} must be in (0, 1]")
    if s["min_trades"] < 1 or s["min_pf"] <= 0:
        raise PromoteError("matrix_gate.min_trades must be >= 1 and min_pf > 0")
    return s


def eval_on_symbol(root: Path, genome: dict, ltf: str, symbol: str) -> dict:
    """Replay one genome on one symbol's {SYM}_{TF}.csv files, validation slice only. Returns {n, exp, pf} or
    {"error": reason}. Any failure to load or replay is an error, so the gate fails closed on it."""
    root = Path(root)
    try:
        cfg = df_mod.load_cfg(root)
        args = df_mod.parse([])
        tfs = sorted({str(ltf).upper()} | {str(genome[k]).upper() for k in ("mtf", "htf") if k in genome})
        args.symbols, args.timeframes = [symbol], tfs
        datas = df_mod.load_csv_datasets(args, cfg, root)
        if not any(d.tf == str(ltf).upper() for d in datas):
            return {"error": f"no {symbol} {ltf} data usable for the gate"}
        eng = df_mod.Engine(datas, args, ltf=str(ltf).upper())
        r = eng.trades(dict(genome, symbol=symbol), GATE_SLICE)
        m = df_mod.metrics(r, eng.risk)
        return {"n": int(m["n"]), "exp": float(m["exp"]), "pf": float(m["pf"])}
    except Exception as e:                       # fail closed: an item that cannot be replayed does not pass
        return {"error": f"replay failed: {e}"}


def _why_fail(res: dict, min_trades: int, min_pf: float):
    if not res or "error" in res:
        return (res or {}).get("error", "no replay result")
    if res["n"] < min_trades:
        return f"{res['n']} trades < {min_trades}"
    if res["exp"] <= 0:
        return "expectancy <= 0"
    if res["pf"] < min_pf:
        return f"pf {res['pf']:.2f} < {min_pf}"
    return None


def gate_decision(results: dict, min_share: float, min_trades: int, min_pf: float) -> dict:
    """Pure decision. `results` maps each tested item (symbol or strategy row) to its replay result. Passes when at
    least ceil(min_share x total) items pass. An empty set refuses: nothing was tested."""
    total = len(results)
    if total == 0:
        raise PromoteError("the gate has nothing to test against")
    need = math.ceil(round(min_share * total, 9))
    failed = {}
    for item, res in results.items():
        why = _why_fail(res, min_trades, min_pf)
        if why:
            failed[item] = why
    return {"passed": (total - len(failed)) >= need, "total": total, "need": need, "failed": failed}


def _write_framework(fw_path: Path, fw: dict) -> None:
    # Back up, then replace atomically so a crash never leaves a half-written framework.json.
    shutil.copy2(fw_path, fw_path.with_suffix(".json.bak"))
    tmp = fw_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(fw, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, fw_path)


def _row_entries(fw: dict):
    """One (row key, template cell) per active strategy row: its first enabled cell."""
    out = {}
    for c in matrix.cells(fw):
        if c["enabled"] and c["row"] not in out:
            out[c["row"]] = fw["strategies"][c["index"]]
    return out


def promote(root: Path, rank: int) -> dict:
    """Add candidate #rank (1-based, as shown in the report) to framework.json as DISABLED matrix cells.

    New Strategy Gate: the candidate must pass the replay gate on every active matrix symbol (plus the candidate's own
    symbol) before anything is staged. Passing stages one disabled cell per symbol. Returns the entry template that
    was cloned for the matrix (its symbol is the candidate's own)."""
    root = Path(root)
    report_path = root / "reports" / "discovery.json"
    fw_path = root / "config" / "framework.json"

    rep = _load_json(report_path)
    if rep.get("applied"):
        raise PromoteError("report is marked applied; re-run discovery before promoting")
    cands = rep.get("candidates") or []
    if not cands:
        raise PromoteError("the last discovery run produced no candidates")
    if not (1 <= int(rank) <= len(cands)):
        raise PromoteError(f"rank must be between 1 and {len(cands)}")
    cand = cands[int(rank) - 1]
    genome = cand.get("genome") or {}

    ok, why = df_mod.live_compatible(genome, ltf=cand["tf"])
    if not ok:
        raise PromoteError(f"candidate #{rank} cannot run live: {why}")

    fw = _load_json(fw_path)
    strategies = fw.setdefault("strategies", [])
    for e in strategies:
        if e.get("type") == "discovered" and (e.get("params") or {}).get("genome") == genome:
            raise PromoteError(f"candidate #{rank} is already in framework.json")
    if genome and any(matrix.is_cell(e) and matrix.row_key(e) == matrix.row_key({"params": {"genome": genome}})
                      for e in strategies):
        raise PromoteError(f"candidate #{rank} strategy is already in framework.json on another symbol")

    settings = gate_settings(root)
    syms = matrix.active_cols(fw)
    if cand["symbol"].strip().upper() not in syms:
        syms.append(cand["symbol"].strip().upper())
    results = {s: eval_on_symbol(root, genome, cand["tf"], s) for s in syms}
    decision = gate_decision(results, settings["min_share"], settings["min_trades"], settings["min_pf"])
    if not decision["passed"]:
        detail = "; ".join(f"{s}: {w}" for s, w in decision["failed"].items())
        raise PromoteError(f"candidate #{rank} failed the new-strategy gate ({decision['total'] - len(decision['failed'])}"
                           f"/{decision['total']} symbols passed, {decision['need']} needed): {detail}")

    test = cand.get("test") or {}
    tf_params = {"mtf": genome["mtf"], "htf": genome["htf"]} if "mtf" in genome else {}
    entry = {
        "type": "discovered",
        "enabled": False,
        "reason": (f"promoted from discovery run {rep.get('generated_at', '?')[:19]} UTC, "
                   f"rank {rank}. Disabled until validate passes and a person enables it."),
        "params": {
            "timeframe": cand["tf"],
            "count": COUNT_BARS,
            "only_symbol": cand["symbol"],
            **tf_params,              # higher frames named here so the replay and the Bot load them
            "genome": genome,
            "candidate": {"score": cand.get("score"), "trades": cand.get("trades"),
                          "holdout_pf": test.get("pf"), "rule": cand.get("desc", ""),
                          "gate": {"symbols": syms, "results": results}},
        },
    }
    matrix.expand_row(fw, entry, symbols=syms)
    _write_framework(fw_path, fw)
    return entry


def promote_symbol(root: Path, symbol: str) -> dict:
    """New Symbol Gate: stage `symbol` from config/symbols.json as DISABLED matrix cells, one per active strategy row,
    only if it passes the replay gate on every active strategy (symbol_min_share, default 100%).
    Refuses when the symbol list is missing: the candidate pool is never guessed."""
    root = Path(root)
    fw_path = root / "config" / "framework.json"
    sym = str(symbol).strip().upper()
    if not sym:
        raise PromoteError("empty symbol")

    offered = _load_json(root / "config" / SYMBOLS_FILE)
    if sym not in [str(s).strip().upper() for s in offered.get("forex", [])]:
        raise PromoteError(f"{sym} is not in config/{SYMBOLS_FILE} (run scripts/export_symbols.py on the broker machine)")

    fw = _load_json(fw_path)
    if sym in matrix.active_cols(fw) or any(c["col"] == sym for c in matrix.cells(fw)):
        raise PromoteError(f"{sym} already has matrix cells in framework.json")
    rows = _row_entries(fw)
    if not rows:
        raise PromoteError("no active strategy rows: enable at least one matrix strategy before testing a symbol")

    settings = gate_settings(root)
    results = {}
    for row, tmpl in rows.items():
        p = tmpl["params"]
        results[row] = eval_on_symbol(root, p["genome"], p["timeframe"], sym)
    decision = gate_decision(results, settings["symbol_min_share"], settings["min_trades"], settings["min_pf"])
    if not decision["passed"]:
        detail = "; ".join(f"{r}: {w}" for r, w in decision["failed"].items())
        raise PromoteError(f"{sym} failed the new-symbol gate ({decision['total'] - len(decision['failed'])}"
                           f"/{decision['total']} strategies passed, {decision['need']} needed): {detail}")

    added = matrix.expand_col(fw, sym, rows=list(rows))
    _write_framework(fw_path, fw)
    return {"symbol": sym, "staged_cells": len(added), "rows": list(rows), "gate": decision}


def bank_rows(root: Path) -> list[dict]:
    """The candidate bank: every candidate from the last run, in rank order, with its live status.
    Status is one of: "promoted (disabled)", "enabled", "ready", or "not live: <reason>".
    Pure read: this never changes any file."""
    root = Path(root)
    try:
        cands = list_candidates(root)
    except PromoteError:
        return []
    try:
        fw = _load_json(root / "config" / "framework.json")
    except PromoteError:
        fw = {"strategies": []}
    entries = [e for e in fw.get("strategies", []) if e.get("type") == "discovered"]
    rows = []
    for i, c in enumerate(cands, 1):
        try:
            rows.append(_bank_row(i, c, entries))
        except Exception as e:      # one unreadable candidate must not hide the others; it cannot be promoted
            rows.append({"rank": i, "symbol": c.get("symbol") if isinstance(c, dict) else None,
                         "tf": None, "family": None, "score": None, "holdout_pf": None, "trades": None,
                         "status": f"unreadable: {type(e).__name__}", "can_promote": False})
    return rows


def _bank_row(i, c, entries):
    genome = c.get("genome") or {}
    test = c.get("test") or {}
    ok, why = df_mod.live_compatible(genome, ltf=c.get("tf"))
    # Matched by strategy row (genome without symbol): the same rule promote() uses to refuse a duplicate.
    row = matrix.row_key({"params": {"genome": genome}})
    match = next((e for e in entries if matrix.row_key(e) == row), None)
    if match is not None:
        status = "enabled" if match.get("enabled", True) else "promoted (disabled)"
    elif ok:
        status = "ready"
    else:
        status = f"not live: {why}"
    return {"rank": i, "symbol": c.get("symbol"), "tf": c.get("tf"),
            "family": genome.get("fam"), "score": c.get("score"),
            "holdout_pf": test.get("pf"), "trades": c.get("trades"),
            "status": status, "can_promote": ok and match is None}


def weights_view(root):
    """Real family and symbol weights from the gene bank, for the dashboard panels. Read-only. A missing bank
    gives empty weights. An unreadable bank reports an error and never invents numbers."""
    path = Path(root) / "state" / "discovery_gene_bank.json"
    try:
        bank = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"family": {}, "symbol": {}, "error": None}
    except (OSError, json.JSONDecodeError) as e:
        return {"family": {}, "symbol": {}, "error": f"gene bank unreadable: {type(e).__name__}"}
    if not isinstance(bank, dict):
        return {"family": {}, "symbol": {}, "error": "gene bank unreadable: not a JSON object"}

    def clean(d):
        out = {}
        if isinstance(d, dict):
            for k, v in d.items():
                try:
                    f = float(v)
                except (TypeError, ValueError):
                    continue
                if math.isfinite(f) and f >= 0:
                    out[str(k)] = f
        return dict(sorted(out.items(), key=lambda kv: -kv[1]))

    return {"family": clean(bank.get("weights")), "symbol": clean(bank.get("symbol_weights")), "error": None}


# ---- Phase 8: strategy, symbol and timeframe are separate promotable items of one candidate ----------------

def promotable_items(root: Path, rank: int) -> dict:
    """What each part of candidate #rank can be promoted as, on its own. Strategy: a disabled framework entry.
    Symbol: a disabled entry in framework.json symbols. Timeframe: a PENDING set, which needs every enabled item to
    validate under it before it becomes active."""
    cands = list_candidates(Path(root))
    if not 1 <= rank <= len(cands):
        raise PromoteError(f"no candidate #{rank}")
    c = cands[rank - 1]
    g = c.get("genome") or {}
    ltf = g.get("ltf") or c.get("tf")
    return {
        "rank": rank,
        "strategy": {"type": "discovered", "fam": g.get("fam"), "flt": g.get("flt")},
        "symbol": c.get("symbol"),
        "timeframe": {"ltf": ltf, "mtf": g.get("mtf"), "htf": g.get("htf")},
    }


def promote_symbol_item(root: Path, rank: int) -> dict:
    """Add candidate #rank's symbol to framework.json symbols, DISABLED. It trades after validate + enable."""
    from algolab.framework import scope
    items = promotable_items(root, rank)
    ops = _load_json(Path(root) / "config" / "ops.json")["symbols"]
    return scope.promote_symbol(Path(root), items["symbol"], ops, source="discovery")


def propose_timeframe_item(root: Path, rank: int) -> dict:
    """Store candidate #rank's timeframe set as PENDING. Nothing changes until every enabled item validates under it."""
    from algolab.framework import scope
    tf = promotable_items(root, rank)["timeframe"]
    return scope.propose_timeframe(Path(root), tf["ltf"], tf["mtf"], tf["htf"])
