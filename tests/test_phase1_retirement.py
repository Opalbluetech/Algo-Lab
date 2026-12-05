"""Phase 1 checks: with no strategies configured, nothing can trade and validation must fail closed."""
import asyncio
import json

import numpy as np
import pandas as pd

from algolab.backtest import validate
from algolab.framework.bot import Bot


class _NoOrderAdapter:
    def __init__(self):
        self.orders = []

    async def candles(self, symbol, tf_name, count):
        n = 60
        idx = pd.date_range("2024-01-01", periods=n, freq="5min")
        close = 1.10 + np.cumsum(np.full(n, 0.0001))
        return pd.DataFrame({"open": close, "high": close + 0.0002, "low": close - 0.0002,
                             "close": close}, index=idx)

    async def open_positions(self):
        return 0

    def market_order(self, symbol, side, lots, sl, tp, magic, deviation):
        self.orders.append((symbol, side, lots))
        return {"ticket": 1, "fill_price": 1.1}


def test_bot_with_no_strategies_places_no_order():
    ad = _NoOrderAdapter()
    bot = Bot(adapter=ad, dry_run=False)          # live mode, but nothing to trade
    assert asyncio.run(bot.run_once()) == []
    assert ad.orders == []


def test_validation_fails_closed_when_no_strategy_is_enabled(tmp_path, monkeypatch):
    cfg = tmp_path / "framework.json"
    cfg.write_text(json.dumps({"enabled": True, "strategies": []}))
    monkeypatch.setattr(validate, "FRAMEWORK_CONFIG", cfg)
    res = validate.framework_replay({"framework_replay_bars": 10})
    assert res["passed"] is False
    assert any("no framework strategies enabled" in r for r in res["reasons"])
