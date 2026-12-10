"""N strategies x M symbols roster helpers for config/framework.json (see docs/DISCOVERY_MATRIX_PLAN.md, section 4).

A matrix cell is a `discovered` entry. Its row is the strategy: the genome without its symbol, so the same
strategy on two symbols shares a row. Its column is the symbol (`params.only_symbol`).

Pure functions. Nothing here reads or writes files. The caller loads framework.json, calls a helper, and writes
the result with scope.write_framework_atomic, which keeps the existing backup and fingerprint rules.
Entries that are not `discovered` (for example seq_* entries) are never touched.
"""
from __future__ import annotations

import copy
import hashlib
import json

MATRIX_TYPE = "discovered"


class MatrixError(ValueError):
    """A matrix change was refused. The message says why."""


def is_cell(entry) -> bool:
    return isinstance(entry, dict) and entry.get("type") == MATRIX_TYPE


def col_key(entry: dict) -> str:
    return str((entry.get("params") or {}).get("only_symbol", "")).strip().upper()


def row_key(entry: dict) -> str:
    """Stable id of the strategy: a hash of the genome with the symbol removed."""
    genome = dict((entry.get("params") or {}).get("genome") or {})
    genome.pop("symbol", None)
    return "row|" + hashlib.sha256(json.dumps(genome, sort_keys=True, default=str).encode()).hexdigest()[:16]


def cells(fw: dict) -> list[dict]:
    """One dict per matrix cell: index in fw["strategies"], row, col, enabled. File order."""
    out = []
    for i, e in enumerate(fw.get("strategies", [])):
        if is_cell(e):
            out.append({"index": i, "row": row_key(e), "col": col_key(e), "enabled": e.get("enabled") is True})
    return out


def active_rows(fw: dict) -> list[str]:
    """Strategies with at least one enabled cell, in first-seen order."""
    seen: list[str] = []
    for c in cells(fw):
        if c["enabled"] and c["row"] not in seen:
            seen.append(c["row"])
    return seen


def active_cols(fw: dict) -> list[str]:
    """Symbols with at least one enabled cell, in first-seen order."""
    seen: list[str] = []
    for c in cells(fw):
        if c["enabled"] and c["col"] not in seen:
            seen.append(c["col"])
    return seen


def active_slots(fw: dict) -> int:
    """active_matrix_slots = (active rows) x (active columns). Used by live/sizing.py risk scaling."""
    return len(active_rows(fw)) * len(active_cols(fw))


def _set_flag(fw: dict, matched: list[dict], flag: bool, what: str) -> list[int]:
    if not matched:
        raise MatrixError(f"no matrix cell for {what}")
    changed = []
    for c in matched:
        entry = fw["strategies"][c["index"]]
        if entry.get("enabled") is not bool(flag):
            entry["enabled"] = bool(flag)
            changed.append(c["index"])
    return changed


def set_row_enabled(fw: dict, row: str, flag: bool) -> list[int]:
    """Row-level switch: enable or disable one strategy across all of its symbols. Other rows are not touched."""
    matched = [c for c in cells(fw) if c["row"] == row]
    return _set_flag(fw, matched, flag, f"row {row}")


def set_col_enabled(fw: dict, col: str, flag: bool) -> list[int]:
    """Column-level switch: enable or disable one symbol across all of its strategies. Other columns are not touched."""
    key = str(col).strip().upper()
    matched = [c for c in cells(fw) if c["col"] == key]
    return _set_flag(fw, matched, flag, f"column {key}")


def _first_cell_of_row(fw: dict, row: str) -> dict:
    for c in cells(fw):
        if c["row"] == row:
            return fw["strategies"][c["index"]]
    raise MatrixError(f"no matrix cell for row {row}")


def _has_cell(fw: dict, row: str, col: str) -> bool:
    return any(c["row"] == row and c["col"] == col for c in cells(fw))


def _clone_for(entry: dict, symbol: str) -> dict:
    new = copy.deepcopy(entry)
    new["enabled"] = False                              # cloned cells are never enabled by the expansion itself
    new["params"]["only_symbol"] = symbol
    new["params"]["genome"]["symbol"] = symbol
    return new


def expand_col(fw: dict, symbol: str, rows: list[str] | None = None) -> list[int]:
    """New symbol: add one DISABLED cell per strategy row, cloned from that row's first cell.
    `rows` limits the expansion to the strategies that were tested (default: every row). Cells that already exist
    are skipped, so the call is idempotent. Returns the indexes of new cells."""
    sym = str(symbol).strip().upper()
    if not sym:
        raise MatrixError("empty symbol")
    all_rows = list(dict.fromkeys(c["row"] for c in cells(fw)))
    if not all_rows:
        raise MatrixError("no matrix rows to expand; add a strategy first")
    rows = all_rows if rows is None else [r for r in rows if r in all_rows]
    added = []
    for row in rows:
        if _has_cell(fw, row, sym):
            continue
        fw.setdefault("strategies", []).append(_clone_for(_first_cell_of_row(fw, row), sym))
        added.append(len(fw["strategies"]) - 1)
    return added


def expand_row(fw: dict, genome_entry: dict, symbols: list[str] | None = None) -> list[int]:
    """New strategy: add one DISABLED cell per column (symbol) for the given entry. `genome_entry` is a full
    discovered entry for one symbol. Symbols default to the existing columns. Idempotent per (row, column)."""
    if not is_cell(genome_entry):
        raise MatrixError("genome_entry must be a discovered entry")
    row = row_key(genome_entry)
    cols = symbols if symbols is not None else list(dict.fromkeys(c["col"] for c in cells(fw)))
    added = []
    for sym in cols:
        key = str(sym).strip().upper()
        if not key:
            raise MatrixError("empty symbol")
        if _has_cell(fw, row, key):
            continue
        fw.setdefault("strategies", []).append(_clone_for(genome_entry, key))
        added.append(len(fw["strategies"]) - 1)
    return added


def entry_symbol(entry: dict) -> str:
    """The optional top-level "symbol" of an entry (seq_* entries). Empty means not keyed: the entry runs on every
    enabled symbol, as before. Discovered entries are not keyed here; they keep their own symbol in params."""
    return str(entry.get("symbol") or "").strip().upper()


def entry_symbols(entry: dict, symbols) -> list[str]:
    """The enabled symbols an entry actually runs on: its own symbol if keyed and enabled, otherwise all of them."""
    enabled = [str(s).strip().upper() for s in symbols]
    key = entry_symbol(entry)
    return [key] if key and key in enabled else ([] if key else enabled)


def live_slots(fw: dict, symbols) -> int:
    """Live slots for risk scaling: every enabled entry counts, once per symbol it trades on.
    A keyed entry is one slot (or none when its symbol is not enabled). A symbol-less seq_* entry trades every
    enabled symbol, so it counts once per symbol. A discovered entry carries its own symbol, so it counts once."""
    total = 0
    enabled = [str(s).strip().upper() for s in symbols]
    for e in fw.get("strategies", []):
        if not isinstance(e, dict) or e.get("enabled") is not True:
            continue
        if entry_symbol(e):
            total += len(entry_symbols(e, enabled))
        elif str(e.get("type", "")).startswith("seq_"):
            total += len(enabled)
        else:
            total += 1
    return total


def seq_clashes(strategies, enabled_only: bool = False) -> set[str]:
    """seq_* types that have a symbol-less entry AND a keyed entry in the same list.

    A symbol-less entry trades every enabled symbol, so next to a keyed entry of the same type it trades that
    entry's symbol too: two orders on one symbol. Entries are counted whether enabled or not unless enabled_only,
    so validation can refuse the pair before either side is turned on."""
    keyed, bare = set(), set()
    for e in strategies or []:
        if not isinstance(e, dict):
            continue
        kind = str(e.get("type", ""))
        if not kind.startswith("seq_") or (enabled_only and e.get("enabled") is not True):
            continue
        (keyed if entry_symbol(e) else bare).add(kind)
    return keyed & bare
