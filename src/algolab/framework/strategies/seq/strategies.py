"""The five seq_* strategies (plan 6.3): BUY and SELL entries from the sequence engine (sequence.py).

Each strategy is one setup kind. The Bot calls signal_frames() with the HTF, MTF and LTF frames (each with a
still-forming last row). Every entry runs through the ladder (ladder_feed.newest_orders): the ladder book sizes
the lots, and the broker disaster stop sits beyond the HTF swing low. Without a ladder context there is no signal.

signal_frames() is pure: no orders, no network, no file writes.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import pandas as pd

from algolab.backtest.engine import atr as atr_series
from algolab.framework.strategies.indicators.hm import hm_direction_cached
from algolab.framework.strategies.multi import MultiTimeframeStrategy, closed
from algolab.framework.strategies.ladder.book import LotSpec
from algolab.framework.strategies.seq import funnel as F
from algolab.framework.strategies.seq.cycle import mtf_cons_touch_time, mtf_touch
from algolab.framework.strategies.seq.ladder_feed import newest_orders
from algolab.framework.strategies.seq.stops import broker_stop


@dataclass
class LadderContext:
    """Per-run inputs the runner gives a seq strategy: account equity, the symbol's broker spec, and the
    personal settings. Set by the runner, never by config files the strategy reads itself (strategies stay pure)."""
    equity: float
    spec: LotSpec
    allocation_pct: float
    atr_multiplier: float                    # THE one ATR multiplier: sizing stop and trail (protect.atr_multiplier)
    target_rr: Optional[float]               # aggressive MTF entries exit at this RR (personal target_rr; None = refused)
    trail_enabled: bool                      # conservative MTF entries exit on the trail (protect.atr_trail_enabled)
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
        self.ladder: LadderContext | None = None     # set by the runner; None = no signal (fail closed)
        self.atr_cache = AtrCache()                  # the runner may share one across the strategy objects it builds

    def signal_frames(self, frames: dict[str, pd.DataFrame]) -> dict | list | None:
        F.hit("bars_evaluated")
        htf = closed(frames[self.htf])
        mtf = closed(frames[self.mtf])
        ltf = closed(frames[self.ltf])
        if self.ladder is None:                        # no ladder context: no sizing config, no signal (fail closed)
            F.block("no_ladder")
            return None
        return self._ladder_signals(htf, mtf, ltf)

    def _ladder_signals(self, htf: pd.DataFrame, mtf: pd.DataFrame, ltf: pd.DataFrame) -> list:
        """One BUY per order the ladder places on the newest closed LTF bar. Empty list = nothing (fail closed).
        The broker stop is the HTF L (plan 6.5); the lots come from the ladder book."""
        lc = self.ladder
        got = mtf_touch(self.kind, mtf)
        if got is None:
            F.block("no_mtf_setup")
            return []
        F.hit("mtf_setup_ok")
        cons_t = mtf_cons_touch_time(self.kind, mtf, got[0], got[1]) if F.active() else None
        if cons_t is not None and cons_t <= ltf.index[-1]:
            F.hit("mtf_conservative_touch")           # the MTF conservative level touched (before HTF/HM gates)
        if not self.hm_confirms("BUY", mtf):          # Hilega-Milega gate (MTF only): no ladder orders without it
            F.block("hm_not_confirmed")
            return []
        F.hit("mtf_hm_ok")
        touch_time = got[0]
        atr_by_time = self._atr_map(ltf)
        orders = newest_orders(self.kind, mtf, htf, ltf, equity=lc.equity, spec=lc.spec,
                               allocation_pct=lc.allocation_pct, aggressive_share=lc.aggressive_share,
                               loss_ceiling=lc.loss_ceiling, per_order_cap=lc.per_order_cap,
                               buffer_room=lc.buffer_room, atr_by_time=atr_by_time,
                               atr_mult=lc.atr_multiplier, buffer_pct=self.sizing_stop_buffer_pct,
                               target_rr=lc.target_rr, trail_enabled=lc.trail_enabled)
        F.hit("orders_emitted", len(orders))
        return [{"side": "BUY", "entry": o.price, "lots": o.lots,
                 "sl": broker_stop(o.price, o.htf_low, self.sizing_stop_buffer_pct), "tp": 0.0,
                 "htf_low": o.htf_low, "sizing_stop": o.stop, "atr": atr_by_time.get(ltf.index[-1]),
                 "trigger_time": str(ltf.index[-1]), "pattern": self.kind, "ocl_id": o.ocl_id, "ladder": True,
                 "atr_period": self.atr_period, "tier": o.tier,
                 "order_key": f"{o.ocl_id}|{o.price:.6f}",
                 "group_id": f"{self.name}|{self.symbol.name}|{touch_time}|{o.tier}", "ltf": self.ltf}
                for o in orders]

    def hm_confirms(self, side: str, mtf: pd.DataFrame) -> bool:
        """Hilega-Milega directional confirmation on the MTF closed bars only: bullish (RSI above its EMA) for a
        BUY, bearish for a SELL. Empty or undefined HM = no confirmation (fail closed). No HTF or LTF check."""
        want = 1 if side == "BUY" else -1
        if len(mtf) == 0:
            return False
        direction = hm_direction_cached(mtf["close"].to_numpy(), self.hm_rsi_period, self.hm_ema_period)
        return int(direction[-1]) == want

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
