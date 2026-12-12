"""Read-only view for the Seq select tab: the last run's rows, each annotated with its framework state, its validation
record and its live journal numbers. Nothing here writes a file or places an order.

Live numbers are per strategy and symbol (every triple of that pair together): the journal does not record the
triple of a closed trade, so the view says so rather than guessing."""
from __future__ import annotations

import json
from pathlib import Path

from algolab.framework import scope
from algolab.framework import seq_select as S
from algolab.ops import journal


def read_results(root: Path) -> dict | None:
    path = Path(root) / "state" / S.RESULTS_FILE
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


def live_stats(rows: list[dict]) -> dict:
    """Closed trades per (strategy, symbol): count and summed broker P&L. Rows without a P&L are skipped."""
    out: dict[tuple[str, str], dict] = {}
    for r in rows:
        if r.get("kind") != "close":
            continue
        pnl = r.get("pnl")
        if not isinstance(pnl, (int, float)) or isinstance(pnl, bool):
            continue
        k = (str(r.get("strategy", "")), str(r.get("symbol", "")).upper())
        d = out.setdefault(k, {"n": 0, "net": 0.0})
        d["n"] += 1
        d["net"] += float(pnl)
    return out


def annotate(root: Path, doc: dict, base: str) -> list[dict]:
    """Each result row plus: framework (not staged / staged (disabled) / enabled), validation (passed or the reason),
    can_enable, and live_trades / live_net for its strategy and symbol."""
    fw = scope.read_framework(root)
    sym_on = {str(e.get("symbol", "")).upper(): e.get("enabled") is True
              for e in fw.get("symbols", []) if isinstance(e, dict)}
    staged: dict[tuple, tuple[int, bool]] = {}
    for i, e in enumerate(fw.get("strategies", [])):
        if not isinstance(e, dict) or not str(e.get("type", "")).startswith("seq_"):
            continue
        p = e.get("params") or {}
        key = (e.get("type"), str(e.get("symbol") or "").upper(), p.get("htf"), p.get("mtf"), p.get("ltf"))
        staged.setdefault(key, (i, e.get("enabled") is True))
    live = live_stats(journal.read())
    out = []
    for r in doc.get("rows", []):
        key = (r["strategy"], r["symbol"], r["htf"], r["mtf"], r["ltf"])
        hit = staged.get(key)
        if hit is None:
            framework, validation, can_enable = "not staged", "not validated", False
        else:
            idx, enabled = hit
            framework = "enabled" if enabled else "staged (disabled)"
            rkey, fp = scope.strategy_fingerprint(root, idx, base)
            ok, why = scope.check_enable(root, rkey, fp)
            validation = "passed" if ok else why
            can_enable = (not enabled) and ok and sym_on.get(r["symbol"]) is True
        lv = live.get((r["strategy"], r["symbol"]), {"n": 0, "net": 0.0})
        out.append({**r, "framework": framework, "validation": validation, "can_enable": can_enable,
                    "symbol_enabled": sym_on.get(r["symbol"]) is True,
                    "live_trades": lv["n"], "live_net": round(lv["net"], 2)})
    return out


def options(root: Path, ops_symbols: list[str]) -> dict:
    """What the tab can offer: symbols (bot list, ops list and the broker offer list when it exists), strategies,
    timeframes and the configured triples. has_data says whether every timeframe of a triple has a CSV."""
    fw = scope.read_framework(root)
    names: list[str] = []
    for s in [e.get("symbol") for e in fw.get("symbols", []) if isinstance(e, dict)] + list(ops_symbols):
        t = str(s or "").strip().upper()
        if t and t not in names:
            names.append(t)
    offer = Path(root) / "config" / "symbols.json"
    if offer.exists():
        try:
            for s in json.loads(offer.read_text(encoding="utf-8")).get("forex", []):
                t = str(s).strip().upper()
                if t and t not in names:
                    names.append(t)
        except (OSError, json.JSONDecodeError, AttributeError):
            pass
    try:
        combos = S.settings(root)["combos"]
    except S.SelectError:
        combos = []
    data = set(S.symbols_with_all_data(Path(root) / "data", combos)) if combos else set()
    return {"symbols": [{"symbol": s, "has_data": s in data, "in_bot": sym_on_list(fw, s)} for s in names],
            "strategies": list(S.SEQ_TYPES), "timeframes": list(S.TF_NAMES),
            "combos": ["/".join(c) for c in combos]}


def sym_on_list(fw: dict, sym: str) -> bool:
    return any(isinstance(e, dict) and str(e.get("symbol", "")).upper() == sym and e.get("enabled") is True
               for e in fw.get("symbols", []))
