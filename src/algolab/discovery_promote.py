"""Promote a discovery candidate into config/framework.json as a DISABLED "discovered" entry.

Used by `algolab promote` (CLI) and the dashboard button. Both are human actions.

What promotion does:
  - Reads reports/discovery.json (written by discovery_factory). Never runs the search.
  - Refuses candidates the live bot cannot run as written (see discovery_factory.live_compatible).
  - Backs up framework.json, then appends one entry with "enabled": false.
  - Refuses a genome that is already in framework.json.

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


def promote(root: Path, rank: int) -> dict:
    """Add candidate #rank (1-based, as shown in the report) to framework.json, disabled.
    Returns the entry that was written."""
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
                          "holdout_pf": test.get("pf"), "rule": cand.get("desc", "")},
        },
    }
    strategies.append(entry)

    # Back up, then replace atomically so a crash never leaves a half-written framework.json.
    shutil.copy2(fw_path, fw_path.with_suffix(".json.bak"))
    tmp = fw_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(fw, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, fw_path)
    return entry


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
    match = next((e for e in entries if (e.get("params") or {}).get("genome") == genome), None)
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
