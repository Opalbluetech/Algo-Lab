"""Edit the funded-account rules (config/prop.json) from the dashboard.

Every save goes through PropRules, so an invalid value is refused and config/prop.json is left as it was.
A save writes a backup (config/prop.json.bak), replaces the file atomically, and appends a line to
state/prop_changes.jsonl with the before and after values. The live cycle reads config/prop.json on every
run, so a saved change applies from the next framework cycle.

Editable here: the numeric and yes/no limits below, and the instrument list (comma-separated; blank means not
set, which blocks entries; XAUUSD must be on it). Not editable here (set them in config/prop.json, a
deliberate step): the enabled switch, firm, phase, the reset time, drawdown_type and drawdown_basis,
weekend_close_utc, and the news block except the three news fields below. Changing account_size_usd is refused while a
saved evaluation state exists for the same firm (it would contradict that state).
"""
from __future__ import annotations

import json
import math
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from algolab.framework.prop import PROP_STATE, PropError, PropRules
from algolab.ops import state as st

TYPES: dict[str, type] = {
    "account_size_usd": float, "max_daily_loss_pct": float, "profit_target_pct": float,
    "min_trading_days": int, "consistency_limit_pct": float, "weekend_hold_allowed": bool,
    "automation_allowed": bool, "max_drawdown_pct": float, "max_lots_total": float, "max_positions": int,
    "buffer_of_daily_room_pct": float, "per_order_max_pct": float, "allowed_instruments": list,
    "drawdown_type": str, "firm_name": str,
}
# News restriction (the news block of prop.json): on/off, and the minutes before and after each news event.
# Edited as "news.<name>" keys.
NEWS_TYPES: dict[str, type] = {"scraper_enabled": bool, "blackout_before_min": float, "blackout_after_min": float}
assert set(TYPES) <= set(PropRules.__dataclass_fields__), "editor lists a field PropRules does not have"


def _cfg_path(root: Path) -> Path:
    return Path(root) / "config" / "prop.json"


def _load(root: Path) -> dict:
    try:
        return json.loads(_cfg_path(root).read_text(encoding="utf-8"))
    except FileNotFoundError as e:
        raise PropError(f"missing {_cfg_path(root)}") from e
    except json.JSONDecodeError as e:
        raise PropError(f"invalid JSON in prop.json: {e}") from e


def _coerce(name: str, value: Any) -> Any:
    t = {**TYPES, **NEWS_TYPES}[name]
    if t is list:
        items = value if isinstance(value, list) else str(value or "").split(",")
        symbols: list[str] = []
        for item in items:
            sym = str(item).strip().upper()
            if sym and sym not in symbols:
                symbols.append(sym)
        return symbols or None
    if t is str:
        s = str(value or "").strip()
        if name == "drawdown_type":
            if s == "":
                return None                                   # not set: entries are blocked (fail closed)
            if s not in ("static", "trailing"):
                raise PropError("drawdown_type must be static or trailing")
            return s
        return s or None                                      # firm_name: blank clears it
    if t is bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.strip().lower() in ("true", "false"):
            return value.strip().lower() == "true"
        raise PropError(f"{name} must be true or false")
    try:
        x = float(value)
    except (TypeError, ValueError) as e:
        raise PropError(f"{name} must be a number") from e
    if not math.isfinite(x):
        raise PropError(f"{name} must be a finite number")
    if t is int:
        if x != int(x):
            raise PropError(f"{name} must be a whole number")
        return int(x)
    return x


def get_active(root: Path) -> dict:
    cfg = _load(root)
    saved = st.read_json(PROP_STATE, None) or {}
    return {
        "profile": cfg.get("firm", ""),
        "description": f"{cfg.get('phase', '')} account, {cfg.get('account_size_usd', '')} USD",
        "enabled": bool(cfg.get("enabled", False)),
        "rules": {k: cfg.get(k) for k in TYPES},
        "news": {k: (cfg.get("news") or {}).get(k) for k in NEWS_TYPES},
        "fields": [{"name": k, "type": TYPES[k].__name__} for k in TYPES],
        "saved_state": {"profile": saved.get("profile"), "status": saved.get("status")} if saved else None,
    }


def save_rules(root: Path, updates: dict) -> dict:
    """Validate and save changes to the editable limits and news fields. Returns the changes made."""
    cfg = _load(root)
    firm = cfg.get("firm", "")
    current = {k: cfg.get(k) for k in TYPES}
    news_cfg = dict(cfg.get("news") or {})
    news_current = {k: news_cfg.get(k) for k in NEWS_TYPES}
    allowed = set(TYPES) | {f"news.{k}" for k in NEWS_TYPES}
    unknown = set(updates) - allowed
    if unknown:
        raise PropError(f"not editable here: {sorted(unknown)}")
    new = dict(current)
    new_news = dict(news_current)
    for k, v in updates.items():
        if k.startswith("news."):
            new_news[k[5:]] = _coerce(k[5:], v)
        else:
            new[k] = _coerce(k, v)
    PropRules.from_dict({**cfg, **new, "news": {**news_cfg, **new_news}})   # raises PropError if invalid

    changes = {k: {"from": current.get(k), "to": new[k]} for k in TYPES if new[k] != current.get(k)}
    changes.update({f"news.{k}": {"from": news_current[k], "to": new_news[k]}
                    for k in NEWS_TYPES if new_news[k] != news_current[k]})
    if not changes:
        return {"profile": firm, "changes": {}}

    saved = st.read_json(PROP_STATE, None) or {}
    if "account_size_usd" in changes and saved and saved.get("profile") == firm:
        raise PropError("account_size_usd cannot change while an evaluation state is saved for this firm")

    cfg.update(new)
    cfg["news"] = {**news_cfg, **new_news}
    path = _cfg_path(root)
    shutil.copy2(path, path.with_suffix(".json.bak"))
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)

    st.STATE_DIR.mkdir(parents=True, exist_ok=True)
    line = {"ts": datetime.now(timezone.utc).isoformat(), "profile": firm, "changes": changes}
    with (st.STATE_DIR / "prop_changes.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(line) + "\n")
    return {"profile": firm, "changes": changes}
