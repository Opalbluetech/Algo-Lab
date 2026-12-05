"""Minimum equity per symbol: the smallest account that can place the broker's minimum lot at the
stop distance the strategy will actually use (plan 6.5 sizing). Pure functions: no broker, no files.

min_equity = min_lot x contract_size x rate x stop_distance / risk_fraction

- min_lot, contract_size: from MT5 symbol_info (live, Windows).
- rate: account currency per quote unit (live tick), from quote_to_account_rate.
- stop_distance: the stop the strategy uses, taken as a high percentile of historical stops so that
  a wide stop still fits (a wider stop needs more equity). Default 90th percentile (owner, 2026-12-05).
- risk_fraction: the per-order loss cap (personal per_order_max_loss_pct / 100).
Fails closed: a missing input gives no equity figure, never a guess.
"""
from __future__ import annotations

import math
from typing import Optional

import numpy as np

DEFAULT_PERCENTILE = 90.0


def stop_percentile(stops: list[float], q: float = DEFAULT_PERCENTILE) -> Optional[float]:
    """q-th percentile of positive, finite stop distances (linear interpolation). None if there are none."""
    clean = [float(s) for s in stops if s is not None and math.isfinite(float(s)) and float(s) > 0]
    if not clean:
        return None
    return float(np.percentile(clean, q))


def min_equity(min_lot: float, contract_size: float, rate: float, stop_distance: float,
               risk_fraction: float) -> Optional[float]:
    """Smallest equity at which the minimum lot risks no more than risk_fraction of equity. None when any
    input is missing or not positive (fail closed)."""
    values = (min_lot, contract_size, rate, stop_distance, risk_fraction)
    if any(v is None or not math.isfinite(float(v)) or float(v) <= 0 for v in values):
        return None
    return float(min_lot) * float(contract_size) * float(rate) * float(stop_distance) / float(risk_fraction)


def table(specs: dict[str, dict], stops: dict[str, list[float]], risk_fraction: float,
          q: float = DEFAULT_PERCENTILE) -> list[dict]:
    """One row per symbol, sorted by minimum equity (unknown last).
    specs[sym] = {"min_lot", "contract_size", "rate"}; stops[sym] = historical stop distances in price units.
    A row with no figure carries the reason."""
    rows = []
    for sym in sorted(specs):
        spec = specs[sym]
        stop = stop_percentile(stops.get(sym, []), q)
        equity = min_equity(spec.get("min_lot"), spec.get("contract_size"), spec.get("rate"), stop, risk_fraction)
        if equity is None:
            reason = "no historical stops" if stop is None else "missing broker spec or conversion rate"
        else:
            reason = None
        rows.append({"symbol": sym, "stop_percentile": q, "stop_distance": stop, "min_equity": equity,
                     "reason": reason})
    return sorted(rows, key=lambda r: (r["min_equity"] is None, r["min_equity"] or 0.0, r["symbol"]))
