"""The five seq_* strategies (plan 6.3): BUY entries from the sequence engine (sequence.py).

Each strategy is one setup kind. The Bot calls signal_frames() with the HTF, MTF and LTF frames (each with a
still-forming last row). The trade dict carries the entry and the stop inputs; the Bot's sizer turns them
into lots (plan 6.4). The sizing stop is max(atr_mult x ATR, HTF stop + buffer), with the HTF stop = entry minus
the HTF swing low. It is None (no order, fail closed) when the ATR or the HTF swing low is missing.

signal_frames() is pure: no orders, no network, no file writes.
"""
from __future__ import annotations

import math

import pandas as pd

from algolab.backtest.engine import atr as atr_series
from algolab.framework.strategies.multi import MultiTimeframeStrategy, closed
from algolab.framework.strategies.seq import sequence as Q


def sizing_stop(entry: float, htf_low: float | None, atr_value: float | None, atr_mult: float = 1.0,
                buffer_pct: float = 0.05) -> float | None:
    """Plan 6.4: max(atr_mult x ATR, (entry - HTF L) + buffer). None (no order) when the ATR or HTF L is missing."""
    if htf_low is None or atr_value is None or not math.isfinite(atr_value) or atr_value <= 0:
        return None
    htf_stop = (entry - htf_low) + buffer_pct / 100.0 * entry
    return max(atr_mult * atr_value, htf_stop)


class SeqStrategy(MultiTimeframeStrategy):
    """Base for the seq_* strategies. Subclasses set `name` and `kind`."""

    kind: str = ""

    def __init__(self, symbol, htf: str = "H1", mtf: str = "M15", ltf: str = "M5", count: int = 300,
                 atr_period: int = 14, sizing_stop_atr_mult: float = 1.0, sizing_stop_buffer_pct: float = 0.05,
                 **extra):
        super().__init__(symbol, ltf, count, htf=htf, mtf=mtf, ltf=ltf, atr_period=atr_period,
                         sizing_stop_atr_mult=sizing_stop_atr_mult,
                         sizing_stop_buffer_pct=sizing_stop_buffer_pct, **extra)
        self.timeframes = (htf, mtf, ltf)          # the LAST name (ltf) is the bar identity for the Bot
        self.htf, self.mtf, self.ltf = htf, mtf, ltf
        self.atr_period = int(atr_period)
        self.sizing_stop_atr_mult = float(sizing_stop_atr_mult)
        self.sizing_stop_buffer_pct = float(sizing_stop_buffer_pct)
        self.entries = 0
        self.exits = 0

    def signal_frames(self, frames: dict[str, pd.DataFrame]) -> dict | None:
        htf = closed(frames[self.htf])
        mtf = closed(frames[self.mtf])
        ltf = closed(frames[self.ltf])
        got = Q.evaluate(self.kind, mtf, htf, ltf, fresh=True)
        if got is None:
            return None
        atr_value = self._atr_at(ltf, got["trigger_time"])
        entry = got["entry"]
        htf_low = got["htf_low"]
        return {
            "side": "BUY",
            "entry": entry,
            "htf_low": htf_low,
            "conservative": got["conservative"],
            "atr": atr_value,
            "sizing_stop": self._sizing_stop(entry, htf_low, atr_value),
            "trigger_time": str(got["trigger_time"]),
            "pattern": self.kind,
        }

    def _atr_at(self, ltf: pd.DataFrame, when) -> float | None:
        series = atr_series(ltf, self.atr_period)
        value = series.loc[when] if when in series.index else None
        if value is None or pd.isna(value):
            return None
        return float(value)

    def _sizing_stop(self, entry: float, htf_low: float | None, atr_value: float | None) -> float | None:
        return sizing_stop(entry, htf_low, atr_value, self.sizing_stop_atr_mult, self.sizing_stop_buffer_pct)

    def signal(self, df: pd.DataFrame) -> dict | None:
        raise TypeError(f"{type(self).__name__} needs three timeframes; the Bot calls signal_frames()")

    # ---- lifecycle hooks: counters only, nothing that changes a decision ----

    def state(self) -> dict:
        return {"entries": self.entries, "exits": self.exits}

    def restore(self, saved: dict) -> None:
        self.entries = int((saved or {}).get("entries", 0))
        self.exits = int((saved or {}).get("exits", 0))

    def on_entry(self) -> None:
        self.entries += 1

    def on_exit(self, reason: str, price: float) -> None:
        self.exits += 1


class SeqEngulfing(SeqStrategy):
    name = "seq_engulfing"
    kind = "egpattern_open"


class SeqEngulfingFail(SeqStrategy):
    name = "seq_engulfing_fail"
    kind = "egpattern_body"


class SeqOcl(SeqStrategy):
    name = "seq_ocl"
    kind = "ocl_key"


class SeqOclSellFailTop(SeqStrategy):
    name = "seq_ocl_sell_fail_top"
    kind = "ocl_top"


class SeqOclSellFailBottom(SeqStrategy):
    name = "seq_ocl_sell_fail_bottom"
    kind = "ocl_bottom"


STRATEGY = [SeqEngulfing, SeqEngulfingFail, SeqOcl, SeqOclSellFailTop, SeqOclSellFailBottom]
