"""Item 5: when the trail ATR is unavailable for an armed group, the exit is still checked (soft stop and
disaster stop stay active) and the gap is reported. Nothing is sent to a broker here (dry run)."""
import asyncio

import numpy as np
import pandas as pd

from algolab.framework.protect import Protection
from algolab.framework.strategies.ladder.group import PositionGroup
from algolab.live import groups as G


class ShortAd:
    """Three closed-looking bars: too few for a 14-bar ATR, so the ATR is NaN."""

    def positions_by_magic(self, magic):
        return [{"ticket": 1}]

    async def candles(self, symbol, timeframe, count):
        idx = pd.date_range("2026-01-01", periods=4, freq="1min")
        close = np.array([1.10, 1.11, 1.12, 1.115])
        return pd.DataFrame({"open": close, "high": close + 0.001, "low": close - 0.001, "close": close}, index=idx)


def test_armed_group_without_atr_reports_the_gap_and_keeps_the_stops(monkeypatch):
    sent = []
    monkeypatch.setattr(G.alerts, "send", lambda text, level="WARNING", key=None, cooldown_min=60: sent.append(text))
    g = PositionGroup(group_id="seq_ocl|EURUSD|t1", symbol="EURUSD", htf_low=1.09, protection=Protection(),
                      target_rr=None, pip=0.0001, ltf="M1", atr_period=14)
    g.add_fill(ticket=1, lots=0.1, price=1.10, stop=1.089)
    g.be_armed = True
    groups = {g.group_id: g}
    tracked = {"1": {"ticket": 1}}
    asyncio.run(G.manage(ShortAd(), groups, tracked, magic=1, deviation=20, dry_run=True))
    assert any("ATR unavailable" in t for t in sent)
    assert g.stop == 1.09 and g.open_lots == 0.1     # nothing closed, soft stop untouched
