# Ready-made strategy classes for the framework.
from __future__ import annotations

import numpy as np
import pandas as pd

from algolab.framework.strategies.base import Strategy
from algolab.framework.strategies.indicators import atr as atr_series
from algolab.framework.strategies.indicators import hm_direction

DEFAULT_MIN_BODY_PCT = 0.5
FIB_ENTRY = 0.886   # entry sits 88.6% of the way back into the engulfing candle's range


def fib_entry_level(high: float, low: float, direction: int, fib: float = FIB_ENTRY) -> float:
    """Entry level inside the engulfing candle, measured from its extreme in the trade direction.
    BUY : high - fib * range (a deep pullback from the high).
    SELL: low  + fib * range (a deep pullback from the low)."""
    rng = high - low
    return high - fib * rng if direction > 0 else low + fib * rng


def body_ratio(df: pd.DataFrame) -> pd.Series:
    """Candle body as a share of its full range (high - low). 0 where the range is 0."""
    rng = df["high"] - df["low"]
    body = (df["close"] - df["open"]).abs()
    return (body / rng.where(rng > 0)).fillna(0.0)


def engulfing(df: pd.DataFrame, min_body_pct: float = DEFAULT_MIN_BODY_PCT) -> pd.Series:
    """+1 bullish engulfing, -1 bearish engulfing, 0 none (evaluated per bar).

    Both candles of the pattern (the engulfed one and the engulfing one) must have a body larger than
    min_body_pct of their range. The default is 0.5, i.e. more than 50 percent. Set it to 0 to ignore body size."""
    o, c = df["open"], df["close"]
    po, pc = o.shift(), c.shift()
    bull = (pc < po) & (c > o) & (o <= pc) & (c >= po)
    bear = (pc > po) & (c < o) & (o >= pc) & (c <= po)
    if min_body_pct > 0:
        if not {"high", "low"} <= set(df.columns):
            raise ValueError("body filter needs high and low columns")
        ok = (body_ratio(df) > min_body_pct) & (body_ratio(df).shift() > min_body_pct)
        bull, bear = bull & ok, bear & ok
    return pd.Series(np.where(bull, 1, np.where(bear, -1, 0)), index=df.index)
