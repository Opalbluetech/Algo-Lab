"""Personal-account risk settings (config/risk.json).

Every value is checked here before anything uses it. An out-of-range or unknown value raises PersonalError,
so nothing is clamped or guessed. Nullable fields (target_rr, max_open_lots_per_instrument) may be null;
live_blockers() lists the null fields that stop live trading.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any, Optional


class PersonalError(ValueError):
    pass


TYPES: dict[str, type] = {
    "per_cycle_loss_ceiling_pct": float, "per_order_max_loss_pct": float,
    "portfolio_cap_pct": float, "per_symbol_cap_pct": float,
    "aggressive_share_pct": float, "aggressive_share_min_pct": float, "aggressive_share_max_pct": float,
    "internal_buffer_pct": float, "sizing_stop_atr_mult": float, "sizing_stop_buffer_pct": float,
    "spread_window_bars": int, "spread_limit_mult": float,
    "peg_tick_size_ticks": int, "peg_bid_fraction": float, "peg_max_attempts": int, "peg_wait_seconds": float,
    "peg_topup_attempts": int,
    "target_rr": float, "max_open_lots_per_instrument": float,
    "matrix_risk_scaling": bool,        # true: per-trade risk / sqrt(active matrix slots) (live/sizing.py)
}
NULLABLE = {"target_rr", "max_open_lots_per_instrument"}
OPTIONAL_DEFAULTS = {"matrix_risk_scaling": True}   # may be absent in older risk.json files
POSITIVE_FLOATS = {k for k, t in TYPES.items() if t is float} - {"aggressive_share_pct", "aggressive_share_min_pct",
                                                              "aggressive_share_max_pct"}


@dataclass(frozen=True)
class PersonalRules:
    per_cycle_loss_ceiling_pct: float
    per_order_max_loss_pct: float
    portfolio_cap_pct: float
    per_symbol_cap_pct: float
    aggressive_share_pct: float
    aggressive_share_min_pct: float
    aggressive_share_max_pct: float
    internal_buffer_pct: float
    sizing_stop_atr_mult: float
    sizing_stop_buffer_pct: float
    spread_window_bars: int
    spread_limit_mult: float
    peg_tick_size_ticks: int
    peg_bid_fraction: float
    peg_max_attempts: int
    peg_wait_seconds: float
    peg_topup_attempts: int
    target_rr: Optional[float]
    max_open_lots_per_instrument: Optional[float]
    matrix_risk_scaling: bool

    @classmethod
    def from_dict(cls, raw: dict) -> "PersonalRules":
        if not isinstance(raw, dict):
            raise PersonalError("rules must be an object")
        unknown = set(raw) - set(TYPES)
        if unknown:
            raise PersonalError(f"unknown personal setting(s): {sorted(unknown)}")
        clean: dict[str, Any] = {}
        for name in TYPES:
            if name not in raw and name in OPTIONAL_DEFAULTS:
                clean[name] = OPTIONAL_DEFAULTS[name]   # older risk.json files: the safe default (scaling on)
                continue
            if name not in raw:
                raise PersonalError(f"{name} is missing")
            clean[name] = _check(name, raw[name])
        lo, hi = clean["aggressive_share_min_pct"], clean["aggressive_share_max_pct"]
        if lo > hi:
            raise PersonalError("aggressive_share_min_pct must not exceed aggressive_share_max_pct")
        share = clean["aggressive_share_pct"]
        if share is None or not (lo <= share <= hi):
            raise PersonalError(f"aggressive_share_pct must be between {lo:g} and {hi:g} (got {share})")
        return cls(**clean)


def coerce(name: str, value: Any) -> Any:
    """Turn a form value into the field's type. Nullable fields accept null, an empty string or 'null'."""
    if name not in TYPES:
        raise PersonalError(f"not editable here: {name}")
    if name in NULLABLE and (value is None or (isinstance(value, str) and value.strip().lower() in ("", "null"))):
        return None
    if TYPES[name] is bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.strip().lower() in ("true", "false"):
            return value.strip().lower() == "true"
        raise PersonalError(f"{name} must be true or false")
    if isinstance(value, bool):
        raise PersonalError(f"{name} must be a number")
    try:
        x = float(value)
    except (TypeError, ValueError) as e:
        raise PersonalError(f"{name} must be a number") from e
    if not math.isfinite(x):
        raise PersonalError(f"{name} must be a finite number")
    if TYPES[name] is int:
        if x != int(x):
            raise PersonalError(f"{name} must be a whole number")
        return int(x)
    return x


def _check(name: str, value: Any) -> Any:
    if value is None:
        if name in NULLABLE:
            return None
        raise PersonalError(f"{name} must be a number, not null")
    x = coerce(name, value)
    if name in POSITIVE_FLOATS or name.endswith("_bars") or name.endswith("_ticks") or name.endswith("attempts"):
        if x <= 0:
            raise PersonalError(f"{name} must be greater than 0 (got {x:g})")
    if name in ("aggressive_share_min_pct", "aggressive_share_max_pct", "aggressive_share_pct"):
        if not 0 < x <= 100:
            raise PersonalError(f"{name} must be between 0 and 100 (got {x:g})")
    return x


def live_blockers(rules: PersonalRules) -> list[str]:
    """Reasons live trading is blocked. Empty list means no blocker from these settings."""
    out = []
    if rules.target_rr is None:
        out.append("target_rr is not set (OPEN): live trading is blocked until a number is saved")
    return out


def load_personal(path: Path) -> PersonalRules:
    try:
        cfg = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError as e:
        raise PersonalError(f"missing {path}") from e
    except json.JSONDecodeError as e:
        raise PersonalError(f"invalid JSON in {Path(path).name}: {e}") from e
    return PersonalRules.from_dict(cfg)


assert set(TYPES) == {f.name for f in fields(PersonalRules)}, "every personal setting needs a type"
