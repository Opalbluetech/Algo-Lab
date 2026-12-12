"""What the framework may trade. Single source of truth: config/framework.json (plan Phase 8).

- `symbols`: list of {"symbol", "enabled", "source"}. Only enabled entries are traded or health-checked.
- `symbols_seeded`: marker written by the one-time migration. Once present, the seed never runs again.
- Every change is one atomic file write (temp file, then replace).
- Enabling any item (symbol or strategy) needs a CURRENT PASSING validation record for that exact item and
  fingerprint. The record is written by the validation runner, never by this module.

Owner rules: an enabled symbol trades only if its own validation passed. A disabled entry never trades.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path

RECORDS_NAME = "validation_items.json"


class ScopeError(Exception):
    """A scope change was refused. The message says why."""


def _fw_path(root: Path) -> Path:
    return Path(root) / "config" / "framework.json"


def read_framework(root: Path) -> dict:
    return json.loads(_fw_path(root).read_text(encoding="utf-8"))


def write_framework_atomic(root: Path, fw: dict) -> None:
    """One atomic write: a crash leaves the old file or the new one, never a half-written file."""
    path = _fw_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():                                   # keep the previous file, as trade setup does
        shutil.copy2(path, path.with_name(path.name + ".bak"))
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(fw, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _ops_symbols(ops_symbols) -> list[str]:
    return [str(s).strip().upper() for s in (ops_symbols or []) if str(s).strip()]


def seed_once(root: Path, ops_symbols) -> bool:
    """One-time migration. If framework.json has no `symbols` key, seed it from the ops.json list (all enabled,
    so an upgraded deployment trades the same symbols it did before) and write the marker in the same write.
    Returns True when it wrote the file. Once seeded, later ops.json edits never change what trades."""
    fw = read_framework(root)
    if "symbols" in fw:
        return False
    fw["symbols"] = [{"symbol": s, "enabled": True, "source": "ops_seed"} for s in _ops_symbols(ops_symbols)]
    fw["symbols_seeded"] = True
    write_framework_atomic(root, fw)
    return True


def enabled_symbols(root: Path, ops_symbols) -> list[str]:
    """Symbols the framework may trade or health-check now. Pure: never writes. See enabled_symbols_from(fw, ops)."""
    return enabled_symbols_from(read_framework(root), ops_symbols)


def enabled_symbols_from(fw: dict, ops_symbols) -> list[str]:
    """Same rule as enabled_symbols, for a framework dict the caller already loaded.
    `symbols` present: its enabled entries, in file order, no duplicates. Key missing (not yet seeded): ops list."""
    if "symbols" not in fw:
        return _ops_symbols(ops_symbols)
    out: list[str] = []
    for e in fw["symbols"]:
        if isinstance(e, dict) and e.get("enabled") is True:
            sym = str(e.get("symbol", "")).strip().upper()
            if sym and sym not in out:
                out.append(sym)
    return out


def promote_symbol(root: Path, symbol: str, ops_symbols, source: str = "discovery") -> dict:
    """Add a symbol to framework.json DISABLED. It trades only after enable_symbol() passes validation."""
    sym = str(symbol).strip().upper()
    if not sym:
        raise ScopeError("empty symbol")
    seed_once(root, ops_symbols)
    fw = read_framework(root)
    if any(isinstance(e, dict) and str(e.get("symbol", "")).upper() == sym for e in fw["symbols"]):
        raise ScopeError(f"{sym} is already in framework.json symbols")
    entry = {"symbol": sym, "enabled": False, "source": source}
    fw["symbols"].append(entry)
    write_framework_atomic(root, fw)
    return entry


def _set_enabled(root: Path, sym: str, flag: bool) -> None:
    fw = read_framework(root)
    hit = [e for e in fw.get("symbols", []) if isinstance(e, dict) and str(e.get("symbol", "")).upper() == sym]
    if len(hit) != 1:
        raise ScopeError(f"{sym} is not in framework.json symbols exactly once")
    hit[0]["enabled"] = bool(flag)
    write_framework_atomic(root, fw)


# ---- validation records: one per item, keyed by item and fingerprint -----------------------------------

def active_timeframe_set(fw: dict) -> dict:
    """The timeframe set the live cycle runs on: {ltf, mtf, htf}. Once a set is activated it is stored in
    `timeframe_set`. Before that, the live strategies' own params are the truth, so they are read here."""
    if fw.get("timeframe_set"):
        ts = fw["timeframe_set"]
        return {"ltf": fw.get("timeframe"), "mtf": ts.get("mtf"), "htf": ts.get("htf")}
    seq = next((e for e in fw.get("strategies", []) if str(e.get("type", "")).startswith("seq_")), None)
    params = (seq or {}).get("params") or {}
    return {"ltf": params.get("ltf") or fw.get("timeframe"), "mtf": params.get("mtf"), "htf": params.get("htf")}


def item_fingerprint(kind: str, payload: dict, fw: dict, base: str, tf_set: dict | None = None) -> str:
    """Hash of everything that decides whether an item's validation still holds: the item, the timeframe set it
    runs on, and `base`, the config fingerprint of every setting that affects trading (validate.config_fingerprint).
    Any change to those makes an old record stale."""
    body = {"kind": kind, "item": payload, "timeframe": tf_set or active_timeframe_set(fw), "base": base}
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()


def item_key(kind: str, payload: dict) -> str:
    return f"{kind}|" + hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _records_path(root: Path) -> Path:
    return Path(root) / "reports" / RECORDS_NAME


def read_records(root: Path) -> dict:
    p = _records_path(root)
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise ScopeError(f"validation records unreadable ({e}); refusing to enable anything") from e
    return data if isinstance(data, dict) else {}


def record_result(root: Path, key: str, fingerprint: str, passed: bool, reasons: list[str]) -> None:
    """Called by the validation runner only. Writes one record atomically."""
    recs = read_records(root)
    recs[key] = {"fingerprint": fingerprint, "passed": bool(passed), "reasons": list(reasons),
                 "at": datetime.now(timezone.utc).isoformat()}
    p = _records_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(recs, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, p)


def check_enable(root: Path, key: str, fingerprint: str) -> tuple[bool, str]:
    """May this item be enabled? Only with a passing record whose fingerprint is the current one."""
    rec = read_records(root).get(key)
    if rec is None:
        return False, "no validation record for this item yet"
    if rec.get("fingerprint") != fingerprint:
        return False, "validation is stale (settings or timeframes changed since the last run)"
    if not rec.get("passed"):
        return False, "validation did not pass: " + "; ".join(rec.get("reasons") or ["no reason recorded"])
    return True, "validation passed and is current"


def symbol_fingerprint(root: Path, symbol: str, base: str, tf_set: dict | None = None) -> tuple[str, str]:
    """(record key, fingerprint) for a symbol item. tf_set None means the active timeframe set."""
    sym = str(symbol).strip().upper()
    fw = read_framework(root)
    payload = {"symbol": sym}
    return item_key("symbol", payload), item_fingerprint("symbol", payload, fw, base, tf_set)


def strategy_fingerprint(root: Path, index: int, base: str, tf_set: dict | None = None) -> tuple[str, str]:
    """(record key, fingerprint) for the strategy entry at framework.json strategies[index]. The timeframe keys
    (htf, mtf, ltf) are not part of the payload: the timeframe set is fingerprinted once, here."""
    fw = read_framework(root)
    e = fw["strategies"][index]
    params = {k: v for k, v in (e.get("params") or {}).items() if k not in ("htf", "mtf", "ltf", "timeframe")}
    payload = {"type": e["type"], "params": params}
    sym = str(e.get("symbol") or "").strip().upper()
    if sym:
        # Keyed (seq_*) entries: the record is per symbol and per triple. Without this, validating seq_ocl on EURUSD
        # would also pass seq_ocl on GBPUSD, and every triple of one type would share one record.
        p = e.get("params") or {}
        payload["symbol"] = sym
        payload["triple"] = [p.get("htf"), p.get("mtf"), p.get("ltf")]
    return item_key("strategy", payload), item_fingerprint("strategy", payload, fw, base, tf_set)


def enable_symbol(root: Path, symbol: str, ops_symbols, base: str) -> None:
    """Enable a symbol only if its own validation record passes and is current. Otherwise raise ScopeError."""
    seed_once(root, ops_symbols)
    key, fp = symbol_fingerprint(root, symbol, base)
    ok, why = check_enable(root, key, fp)
    if not ok:
        raise ScopeError(f"cannot enable {str(symbol).upper()}: {why}")
    _set_enabled(root, str(symbol).strip().upper(), True)


def disable_symbol(root: Path, symbol: str, ops_symbols) -> None:
    """Disabling is always allowed (safe direction)."""
    seed_once(root, ops_symbols)
    _set_enabled(root, str(symbol).strip().upper(), False)


def enable_strategy(root: Path, index: int, base: str) -> None:
    """Enable framework.json strategies[index] only with its own current passing validation record."""
    key, fp = strategy_fingerprint(root, index, base)
    ok, why = check_enable(root, key, fp)
    if not ok:
        raise ScopeError(f"cannot enable strategy #{index}: {why}")
    fw = read_framework(root)
    fw["strategies"][index]["enabled"] = True
    write_framework_atomic(root, fw)


# ---- timeframe promotion (plan Phase 8): a pending set, validated by every enabled item, then activated atomically

TF_ORDER_KEYS = ("ltf", "mtf", "htf")


def with_timeframe_set(fw: dict, tf_set: dict) -> dict:
    """A copy of the framework dict with a timeframe set applied: the top-level `timeframe` (LTF) and the htf, mtf and
    ltf params of every seq_ strategy. Activation writes this result; validation under a pending set uses it in memory
    only, so both always agree. Discovery entries keep their own genome timeframes (see plan)."""
    out = copy.deepcopy(fw)
    out["timeframe"] = tf_set["ltf"]
    for e in out.get("strategies", []):
        if str(e.get("type", "")).startswith("seq_"):
            params = e.setdefault("params", {})
            params["ltf"], params["mtf"], params["htf"] = tf_set["ltf"], tf_set["mtf"], tf_set["htf"]
    return out


def propose_timeframe(root: Path, ltf: str, mtf: str, htf: str) -> dict:
    """Store a PENDING timeframe set. A set always has MTF, HTF and LTF (owner rule), with mtf > htf > ltf.
    Nothing trades on it until activate_timeframe() passes."""
    from algolab.framework.timeframe import TimeFrame
    ltf, mtf, htf = (str(x).upper() if x else None for x in (ltf, mtf, htf))
    if not (ltf and mtf and htf):
        raise ScopeError("a timeframe set needs MTF, HTF and LTF")
    if not (TimeFrame(mtf).seconds > TimeFrame(htf).seconds > TimeFrame(ltf).seconds):
        raise ScopeError(f"hierarchy must be mtf > htf > ltf, got mtf={mtf} htf={htf} ltf={ltf}")
    pending = {"ltf": ltf, "mtf": mtf, "htf": htf}
    fw = read_framework(root)
    if pending == active_timeframe_set(fw):
        raise ScopeError("that timeframe set is already active")
    fw["timeframe_pending"] = pending
    write_framework_atomic(root, fw)
    return pending


def timeframe_blockers(root: Path, base: str) -> list[str]:
    """Every enabled symbol and enabled strategy that lacks a current PASSING record for the PENDING set.
    An empty list means the pending set may be activated."""
    fw = read_framework(root)
    pending = fw.get("timeframe_pending")
    if not pending:
        return ["no pending timeframe set"]
    blockers = []
    for e in fw.get("symbols", []):
        if isinstance(e, dict) and e.get("enabled") is True:
            key, fp = symbol_fingerprint(root, e["symbol"], base, pending)
            ok, why = check_enable(root, key, fp)
            if not ok:
                blockers.append(f"symbol {e['symbol']}: {why}")
    for i, e in enumerate(fw.get("strategies", [])):
        if e.get("enabled") is True:
            key, fp = strategy_fingerprint(root, i, base, pending)
            ok, why = check_enable(root, key, fp)
            if not ok:
                blockers.append(f"strategy #{i} {e.get('type')}: {why}")
    return blockers


def activate_timeframe(root: Path, base: str) -> dict:
    """Make the pending set active in ONE atomic write, only if every enabled item passes under it. Also sets the
    cycle interval to the LTF length, as the framework requires."""
    from algolab.framework.timeframe import TimeFrame
    blockers = timeframe_blockers(root, base)
    if blockers:
        raise ScopeError("cannot activate the timeframe set: " + "; ".join(blockers))
    fw = read_framework(root)
    pending = fw["timeframe_pending"]
    fw = with_timeframe_set(fw, pending)
    fw.pop("timeframe_pending", None)
    fw["timeframe_set"] = {"mtf": pending["mtf"], "htf": pending["htf"]}
    fw["cycle_interval_minutes"] = TimeFrame(pending["ltf"]).seconds // 60
    write_framework_atomic(root, fw)
    return active_timeframe_set(fw)
