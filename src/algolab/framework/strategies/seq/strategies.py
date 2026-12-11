"""The five seq_* strategies (plan 6.3): BUY entries from the sequence engine (sequence.py).

Each strategy is one setup kind. The Bot calls signal_frames() with the HTF, MTF and LTF frames (each with a
still-forming last row). The trade dict carries the entry and the stop inputs; the Bot's sizer turns them
into lots (plan 6.4). The sizing stop is max(atr_mult x ATR, HTF stop + buffer), with the HTF stop = entry minus
the HTF swing low. It is None (no order, fail closed) when the ATR or the HTF swing low is missing.

signal_frames() is pure: no orders, no network, no file writes.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional

import pandas as pd

from algolab.backtest.engine import atr as atr_series
from algolab.framework.strategies.indicators.hm import hm_direction_cached
from algolab.framework.strategies.multi import MultiTimeframeStrategy, closed
from algolab.framework.strategies.seq import sequence as Q
from algolab.framework.strategies.ladder.book import LotSpec
from algolab.framework.strategies.seq.cycle import mtf_touch
from algolab.framework.strategies.seq.ladder_feed import newest_orders
from algolab.framework.strategies.seq.stops import broker_stop, sizing_stop


@dataclass
class LadderContext:
    """Per-run inputs the runner gives a seq strategy: account equity, the symbol's broker spec, and the
    personal settings. Set by the runner, never by config files the strategy reads itself (strategies stay pure)."""
    equity: float
    spec: LotSpec
    allocation_pct: float
    atr_multiplier: float                    # THE one ATR multiplier: sizing stop and trail (protect.atr_multiplier)
    aggressive_share: float = 0.60
    loss_ceiling: float = 0.005
    per_order_cap: float = 0.004
    buffer_room: Optional[float] = None


@dataclass
class AtrCache:
    """ATR by bar time for one symbol, one LTF and one period. Valid for the whole run that owns it: the same
    bar time must mean the same bar. Owned by whoever builds the strategies (the runner), so a new run starts empty."""
    by_time: dict = field(default_factory=dict)
    last: object = None                      # newest bar time already in by_time


class SeqStrategy(MultiTimeframeStrategy):
    """Base for the seq_* strategies. Subclasses set `name` and `kind`."""

    kind: str = ""

    def __init__(self, symbol, htf: str = "H1", mtf: str = "M15", ltf: str = "M5", count: int = 300,
                 atr_period: int = 14, sizing_stop_buffer_pct: float = 0.05,
                 hm_rsi_period: int = 9, hm_ema_period: int = 3, **extra):
        super().__init__(symbol, ltf, count, htf=htf, mtf=mtf, ltf=ltf, atr_period=atr_period,
                         sizing_stop_buffer_pct=sizing_stop_buffer_pct, **extra)
        self.timeframes = (htf, mtf, ltf)          # the LAST name (ltf) is the bar identity for the Bot
        self.htf, self.mtf, self.ltf = htf, mtf, ltf
        self.atr_period = int(atr_period)
        self.sizing_stop_buffer_pct = float(sizing_stop_buffer_pct)
        self.hm_rsi_period = int(hm_rsi_period)     # Hilega-Milega gate (same defaults as the scanner)
        self.hm_ema_period = int(hm_ema_period)
        self.entries = 0
        self.exits = 0
        self.ladder: LadderContext | None = None     # set by the runner; None = single-trigger signals
        self.atr_cache = AtrCache()                  # the runner may share one across the strategy objects it builds

    def signal_frames(self, frames: dict[str, pd.DataFrame]) -> dict | list | None:
        htf = closed(frames[self.htf])
        mtf = closed(frames[self.mtf])
        ltf = closed(frames[self.ltf])
        if self.ladder is not None:
            return self._ladder_signals(htf, mtf, ltf)
        # Without a ladder context there is no sizing configuration: no signal (fail closed). The single-trigger
        # body below is unreachable and is removed by the single-path change.
        if self.ladder is None:
            return None
        got = Q.evaluate(self.kind, mtf, htf, ltf, fresh=True)
        if got is None:
            return None
        if not self.hm_confirms("BUY", htf, mtf):     # Hilega-Milega gate: fail closed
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

    def _ladder_signals(self, htf: pd.DataFrame, mtf: pd.DataFrame, ltf: pd.DataFrame) -> list:
        """One BUY per order the ladder places on the newest closed LTF bar. Empty list = nothing (fail closed).
        The broker stop is the HTF L (plan 6.5); the lots come from the ladder book, not the single-trigger sizer."""
        lc = self.ladder
        got = mtf_touch(self.kind, mtf)
        if got is None:
            return []
        if not self.hm_confirms("BUY", htf, mtf):     # Hilega-Milega gate: no ladder orders without it
            return []
        touch_time = got[0]
        atr_by_time = self._atr_map(ltf)
        orders = newest_orders(self.kind, mtf, htf, ltf, equity=lc.equity, spec=lc.spec,
                               allocation_pct=lc.allocation_pct, aggressive_share=lc.aggressive_share,
                               loss_ceiling=lc.loss_ceiling, per_order_cap=lc.per_order_cap,
                               buffer_room=lc.buffer_room, atr_by_time=atr_by_time,
                               atr_mult=lc.atr_multiplier, buffer_pct=self.sizing_stop_buffer_pct)
        group_id = f"{self.name}|{self.symbol.name}|{touch_time}"
        return [{"side": "BUY", "entry": o.price, "lots": o.lots,
                 "sl": broker_stop(o.price, o.htf_low, self.sizing_stop_buffer_pct), "tp": 0.0,
                 "htf_low": o.htf_low, "sizing_stop": o.stop, "atr": atr_by_time.get(ltf.index[-1]),
                 "trigger_time": str(ltf.index[-1]), "pattern": self.kind, "ocl_id": o.ocl_id, "ladder": True,
                 "atr_period": self.atr_period,
                 "order_key": f"{o.ocl_id}|{o.price:.6f}", "group_id": group_id, "ltf": self.ltf}
                for o in orders]

    def hm_confirms(self, side: str, htf: pd.DataFrame, mtf: pd.DataFrame) -> bool:
        """Hilega-Milega directional confirmation on the HTF and the MTF closed bars: bullish (RSI above its EMA)
        for a BUY, bearish for a SELL. Both layers must agree. Empty or undefined HM = no confirmation."""
        want = 1 if side == "BUY" else -1
        for frame in (htf, mtf):
            if len(frame) == 0:
                return False
            direction = hm_direction_cached(frame["close"].to_numpy(), self.hm_rsi_period, self.hm_ema_period)
            if int(direction[-1]) != want:
                return False
        return True

    def _atr_map(self, ltf: pd.DataFrame) -> dict:
        """ATR by LTF bar time, from self.atr_cache. The ATR at a bar uses only that bar and the ones before it, so
        a value, once computed, never changes. Only the bars newer than the last ones cached are computed, on a
        tail that holds the atr_period bars before them: the result is the same as computing the whole series.
        Bars that have no full ATR yet (NaN) are not cached, so they are computed again once their history is there."""
        cache, n = self.atr_cache, self.atr_period
        if len(ltf.index) == 0:
            return cache.by_time
        fresh_from = 0 if cache.last is None else int(ltf.index.searchsorted(cache.last, side="right"))
        if fresh_from < len(ltf.index):
            tail = ltf.iloc[max(fresh_from - n - 1, 0):]
            series = atr_series(tail, n).dropna()
            series = series[series.index >= ltf.index[fresh_from]]
            cache.by_time.update({t: float(v) for t, v in series.items()})
            cache.last = ltf.index[-1]
        return cache.by_time

    def _atr_at(self, ltf: pd.DataFrame, when) -> float | None:
        series = atr_series(ltf, self.atr_period)
        value = series.loc[when] if when in series.index else None
        if value is None or pd.isna(value):
            return None
        return float(value)

    def _sizing_stop(self, entry: float, htf_low: float | None, atr_value: float | None) -> float | None:
        return sizing_stop(entry, htf_low, atr_value, self.ladder.atr_multiplier, self.sizing_stop_buffer_pct)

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
