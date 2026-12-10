"""Per-item validation runner (plan Phase 8).

Each item gets its own replay and its own record, keyed by item and fingerprint (framework/scope.py):
  - symbol:   replays the ENABLED strategies on that one symbol only.
  - strategy: replays one framework.json strategies[index] alone, on the ENABLED symbols.

Records are the only input to the enable gate. A failing or missing replay writes a failing record, so an item can
never be enabled without a current pass.

Usage:  python -m algolab.backtest.item_validate [--root DIR] symbol EURUSD [--pending]
        python -m algolab.backtest.item_validate [--root DIR] strategy 3 [--pending]
Exit code: 0 passed, 1 replay failed, 2 refused before any replay.
"""
from __future__ import annotations

import json
import sys

from algolab.backtest import validate as V
from algolab.framework import matrix, scope
from algolab.framework.scope import ScopeError


def _ops_symbols() -> list[str]:
    return json.loads((V.ROOT / "config" / "ops.json").read_text(encoding="utf-8"))["symbols"]


def _target_set(root, pending: bool):
    """None validates against the active set. pending=True validates against framework.json timeframe_pending."""
    if not pending:
        return None
    tf = scope.read_framework(root).get("timeframe_pending")
    if not tf:
        raise ScopeError("no pending timeframe set to validate against")
    return tf


def precheck_symbol(symbol: str, pending: bool = False) -> str:
    """Every refusal for a symbol run, raised before any replay starts. Returns the normalised symbol."""
    sym = str(symbol).strip().upper()
    listed = [e for e in scope.read_framework(V.ROOT).get("symbols", [])
              if isinstance(e, dict) and str(e.get("symbol", "")).upper() == sym]
    if len(listed) != 1:
        raise ScopeError(f"{sym} must be listed exactly once in framework.json symbols before it can be validated")
    _target_set(V.ROOT, pending)
    return sym


def precheck_strategy(index: int, pending: bool = False) -> int:
    """Every refusal for a strategy run, raised before any replay starts."""
    fw = scope.read_framework(V.ROOT)
    if not isinstance(index, int) or not 0 <= index < len(fw["strategies"]):
        raise ScopeError(f"no strategy #{index} in framework.json")
    kind = fw["strategies"][index]["type"]
    key = matrix.entry_symbol(fw["strategies"][index])
    # Uniqueness is by (type, symbol): one seq_* per symbol is fine, two symbol-less of one type are not.
    same = [i for i, e in enumerate(fw["strategies"]) if e["type"] == kind and matrix.entry_symbol(e) == key]
    if len(same) > 1:
        raise ScopeError(f"cannot validate strategy #{index} alone: {kind} appears {len(same)} times in "
                         f"framework.json (entries {same})")
    # A symbol-less seq_* entry next to a keyed one of the same type would trade the keyed symbol twice.
    if kind in matrix.seq_clashes(fw["strategies"]):
        raise ScopeError(f"cannot validate strategy #{index}: {kind} has both a symbol-less entry and a keyed "
                         f"(symbol) entry in framework.json. Remove one; a symbol-less entry double-trades the keyed "
                         f"symbol.")
    _target_set(V.ROOT, pending)
    return index


def validate_symbol(symbol: str, pending: bool = False) -> dict:
    """Replay the enabled strategies on this one symbol and record the result for the symbol item.
    pending=True replays under the pending timeframe set, so its record can clear a timeframe blocker."""
    sym = str(symbol).strip().upper()
    root = V.ROOT
    precheck_symbol(sym, pending)
    tf = _target_set(root, pending)
    base = V.item_base_fingerprint()
    key, fp = scope.symbol_fingerprint(root, sym, base, tf)
    res = V.framework_replay(cfg={}, symbols=[sym], timeframe=tf, entry_only=True)
    scope.record_result(root, key, fp, res["passed"], res["reasons"])
    return res


def validate_strategy(index: int, pending: bool = False) -> dict:
    """Replay framework.json strategies[index] alone on the enabled symbols and record it for the strategy item."""
    root = V.ROOT
    precheck_strategy(index, pending)       # run_e2e selects by type, so duplicate types are refused, not guessed
    fw = scope.read_framework(root)
    tf = _target_set(root, pending)
    base = V.item_base_fingerprint()
    key, fp = scope.strategy_fingerprint(root, index, base, tf)
    syms = scope.enabled_symbols(root, _ops_symbols())
    own_symbol = matrix.entry_symbol(fw["strategies"][index])
    if own_symbol:                           # a keyed entry is replayed on its own symbol only
        syms = [own_symbol]
    res = V.framework_replay(cfg={}, symbols=syms, only_strategy=index, timeframe=tf)
    scope.record_result(root, key, fp, res["passed"], res["reasons"])
    return res


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="python -m algolab.backtest.item_validate")
    ap.add_argument("--root", default=None, help="the repo root to validate (default: the profile's root)")
    sub = ap.add_subparsers(dest="kind", required=True)
    for name in ("symbol", "strategy"):
        p = sub.add_parser(name)
        p.add_argument("item")
        p.add_argument("--pending", action="store_true", help="validate against the pending timeframe set")
    a = ap.parse_args(argv)
    if a.root:
        from pathlib import Path
        V.ROOT = Path(a.root)
        V.FRAMEWORK_CONFIG = V.ROOT / "config" / "framework.json"
        V.REPORT = V.ROOT / "reports" / "validation.json"
    try:
        res = validate_symbol(a.item, a.pending) if a.kind == "symbol" else validate_strategy(int(a.item), a.pending)
    except ScopeError as e:                 # a refusal is not a failed replay: exit 2 tells them apart
        print(json.dumps({"passed": False, "refused": True, "reasons": [str(e)]}, indent=2))
        return 2
    print(json.dumps(res, indent=2, default=str))
    return 0 if res["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
if __name__ == "__main__":
    sys.exit(main())
