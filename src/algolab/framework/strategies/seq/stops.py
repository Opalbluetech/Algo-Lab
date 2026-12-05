"""Sizing stop (plan 6.4), shared by the strategies and the ladder feed. Pure."""
from __future__ import annotations

import math


def sizing_stop(entry: float, htf_low: float | None, atr_value: float | None, atr_mult: float = 1.0,
                buffer_pct: float = 0.05) -> float | None:
    """max(atr_mult x ATR, (entry - HTF L) + buffer). None (no order) when the ATR or the HTF L is missing."""
    if htf_low is None or atr_value is None or not math.isfinite(atr_value) or atr_value <= 0:
        return None
    htf_stop = (entry - htf_low) + buffer_pct / 100.0 * entry
    return max(atr_mult * atr_value, htf_stop)
