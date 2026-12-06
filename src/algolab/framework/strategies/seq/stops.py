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


def broker_stop(entry: float, htf_low: float, buffer_pct: float = 0.05) -> float:
    """Broker disaster stop: beyond the HTF low by the same buffer the sizing uses (plan 6.4/6.5).
    Equal to entry - the structure term of sizing_stop, so the lots are sized to this stop's distance.
    Placed exactly on the low, an ordinary wick through the structure closes the trade (DISASTER)."""
    return htf_low - buffer_pct / 100.0 * entry
