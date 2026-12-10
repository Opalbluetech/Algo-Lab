# LIVE strategy built from a discovery candidate. One file serves every promoted genome: the genome
# (entry family, filter, SL/TP) comes from config/framework.json, and the signal logic is the SAME code
# discovery backtested (discovery_factory.sig_and_fill_for_genome, or sig_and_fill_for_genome_mtf for
# multi-timeframe genomes). So live cannot drift from the test.
#
# Rules:
#   - Only the last CLOSED bar counts. The forming bar is dropped before the signal is computed, on every frame.
#   - Multi-timeframe genomes (mtf/htf) read the higher frames the Bot fetches (uses_frames is True). The higher
#     bars are aligned exactly as the backtest aligns them: a higher bar counts only once it has closed by the
#     LTF bar's open. A missing or stale higher bar raises, so the Bot logs it and places no order (fail closed).
#   - Entry is a market order (next bar open, the same as the backtest's next-open entry).
#   - Broker-side SL and TP (ATR multiples from the genome), plus the genome's fixed hold as a time exit.
#     The position manager applies the hold (positions.new_plain_record hold_bars), so live closes on the same
#     bar the backtest does. No trail and no breakeven: the backtest does not model them, so live must not.
#   - Only the symbol named in params["only_symbol"] trades. Promotion writes it, so one candidate
#     never trades symbols it was not tested on.
#   - Genomes whose entry needs a resting limit (fib families) are refused at construction.
from __future__ import annotations

import math

import pandas as pd

from algolab.framework.strategies.base import Strategy

MIN_BARS = 300          # enough history for the indicators in any family (EMA 200, Ichimoku, ...)


class DiscoveredStrategy(Strategy):
    name = "discovered"

    def __init__(self, symbol, timeframe="M15", count=400, genome=None, only_symbol=None, **extra):
        if not isinstance(genome, dict):
            raise ValueError("discovered: params.genome is required (a candidate from reports/discovery.json)")
        from algolab import discovery_factory as df_mod           # lazy: keeps MT5-free imports clean
        ok, why = df_mod.live_compatible(genome, ltf=timeframe)
        if not ok:
            raise ValueError(f"discovered: genome not live-compatible: {why}")
        super().__init__(symbol, timeframe, count, genome=genome, only_symbol=only_symbol, **extra)
        self.genome = genome
        self.only_symbol = only_symbol
        self._df = df_mod
        if self.uses_frames:
            # The Bot fetches every frame in this tuple; the LAST name is the LTF (bar identity for dedupe).
            self.timeframes = (str(genome["mtf"]).upper(), str(genome["htf"]).upper(), self.timeframe.value)

    @property
    def uses_frames(self) -> bool:
        """True for a multi-timeframe genome. The Bot then calls signal_frames() instead of signal()."""
        return "mtf" in self.genome

    def _trade(self, closed: pd.DataFrame, s: int) -> dict | None:
        if s == 0:
            return None
        atr_v = float(self._df.Ind(closed).atr(14)[-1])
        if not math.isfinite(atr_v) or atr_v <= 0:
            return None
        return {"side": "BUY" if s == 1 else "SELL", "atr": atr_v,
                "sl_dist": float(self.genome["sl"]) * atr_v,
                "tp_dist": float(self.genome["tp"]) * atr_v,
                "time": str(closed.index[-1])}

    def signal(self, df: pd.DataFrame) -> dict | None:
        if self.uses_frames:
            raise TypeError("multi-timeframe discovered genome: the Bot calls signal_frames()")
        if self.only_symbol and self.symbol.name != self.only_symbol:
            return None
        if len(df) < MIN_BARS + 1:
            return None
        closed = df.iloc[:-1]                                      # drop the still-forming bar
        sig, _fill = self._df.sig_and_fill_for_genome(closed, self.genome)
        return self._trade(closed, int(sig[-1]))

    def signal_frames(self, frames: dict[str, pd.DataFrame]) -> dict | None:
        if not self.uses_frames:
            raise TypeError("single-timeframe discovered genome: the Bot calls signal()")
        if self.only_symbol and self.symbol.name != self.only_symbol:
            return None
        ltf_name = self.timeframes[-1]
        closed = frames[ltf_name].iloc[:-1]                        # drop the forming bar on every frame
        if len(closed) < MIN_BARS + 1:
            return None
        higher = {tf: frames[tf].iloc[:-1] for tf in self.timeframes[:-1]}
        sig, _fill = self._df.sig_and_fill_for_genome_mtf(closed, self.genome, higher)
        return self._trade(closed, int(sig[-1]))


# Plugin registry export. Promoted candidates are config entries of type "discovered".
STRATEGY = DiscoveredStrategy
