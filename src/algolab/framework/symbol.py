"""ForexSymbol: a ready-made wrapper around one instrument. It talks to the broker only through an
adapter (Mt5Adapter or any object with the same methods), so it can be tested without MT5."""
from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from algolab.framework.timeframe import TimeFrame

GOLD_PIP = 0.1   # one gold pip = 10 cents (the MT5 point for XAUUSD is 0.01). Confirm against the broker spec.


@dataclass(frozen=True)
class ForexSymbol:
    name: str

    @property
    def pip(self) -> float:
        """Price size of one pip: 0.01 for JPY pairs, 0.1 for gold (XAU, audit A11), 0.0001 for the rest.
        Gold is quoted to cents, so the forex 0.0001 made every cost-in-pips setting about 1000 times too small."""
        if self.name.startswith("XAU"):
            return GOLD_PIP
        return 0.01 if "JPY" in self.name[:6] else 0.0001


    async def candles(self, adapter, timeframe: TimeFrame = TimeFrame.H4,
                      count: int = 300) -> pd.DataFrame:
        """Oldest first. The LAST row is the bar still forming; the one before it is the last closed bar."""
        return await adapter.candles(self.name, TimeFrame(timeframe).value, count)

    def info(self, adapter) -> dict:
        return adapter.symbol_info(self.name)

    def tick(self, adapter) -> dict:
        return adapter.tick(self.name)


class CandleCache:
    """Candle fetches shared within ONE cycle (the group manager and the Bot). A request is served from a cached
    frame of the same symbol and timeframe that holds at least as many bars: the newest `count` rows of it. A
    fresh frame replaces the cached one only when it is longer. Build one per cycle; never keep it across cycles,
    or a stale frame would be served."""

    def __init__(self) -> None:
        self._frames: dict = {}

    async def get(self, adapter, symbol: "ForexSymbol", timeframe, count: int) -> pd.DataFrame:
        key = (symbol.name, TimeFrame(timeframe).value)
        hit = self._frames.get(key)
        if hit is not None and len(hit) >= count:
            return hit.iloc[-count:].copy()
        df = await symbol.candles(adapter, timeframe, count)
        if hit is None or len(df) > len(hit):
            self._frames[key] = df
        return df.copy()
