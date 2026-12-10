"""Audit C1: a stale tick must not set the server-time offset used to stamp bars (fail closed)."""
import asyncio
import json
import types

import pandas as pd
import pytest

from algolab.live import adapter as A


class _Clock:
    def __init__(self, t):
        self.t = t

    def time(self):
        return self.t


def _adapter(server_now, tick_time, bar_epoch):
    tick = types.SimpleNamespace(bid=1.1, ask=1.1001, time=tick_time)
    rates = [{"time": bar_epoch, "open": 1.0, "high": 1.2, "low": 0.9, "close": 1.1}]
    mt5 = types.SimpleNamespace(
        symbol_select=lambda *a, **k: True,
        symbol_info_tick=lambda *a, **k: tick,
        terminal_info=lambda *a, **k: types.SimpleNamespace(connected=True),
        copy_rates_from_pos=lambda *a, **k: rates,
        last_error=lambda: (0, "ok"),
        **{f"TIMEFRAME_{t}": 1 for t in A.TIMEFRAMES},
    )
    ad = A.Mt5Adapter()
    ad.mt5 = mt5
    return ad


UTC_NOW = 1_700_000_000
BROKER = 3 * 3600


@pytest.fixture(autouse=True)
def _configured_offset_matches_broker(monkeypatch):
    """The mock broker runs at UTC+3, so the configured fallback offset is +3 h for these tests."""
    monkeypatch.setattr(A, "time_settings", lambda: {"reference_symbol": "BTCUSD", "fallback_offset_s": 3 * 3600})


def test_a_two_hour_old_tick_fails_closed(monkeypatch):
    monkeypatch.setattr(A, "time", _Clock(UTC_NOW))
    server_now = UTC_NOW + BROKER
    ad = _adapter(server_now=server_now, tick_time=server_now - 2 * 3600, bar_epoch=server_now)
    with pytest.raises(A.AdapterError, match="stale"):
        asyncio.run(ad.candles("EURUSD", "M5", 1))


def test_a_fresh_tick_still_gives_utc_bars(monkeypatch):
    monkeypatch.setattr(A, "time", _Clock(UTC_NOW))
    server_now = UTC_NOW + BROKER
    ad = _adapter(server_now=server_now, tick_time=server_now - 1, bar_epoch=server_now)
    df = asyncio.run(ad.candles("EURUSD", "M5", 1))
    assert df.index[0] == pd.Timestamp(UTC_NOW, unit="s")


def test_an_offset_beyond_fourteen_hours_fails_closed(monkeypatch):
    monkeypatch.setattr(A, "time", _Clock(UTC_NOW))
    server_now = UTC_NOW + 15 * 3600
    ad = _adapter(server_now=server_now, tick_time=server_now, bar_epoch=server_now)
    with pytest.raises(A.AdapterError, match="offset"):
        asyncio.run(ad.candles("EURUSD", "M5", 1))


def test_no_tick_time_fails_closed(monkeypatch):
    monkeypatch.setattr(A, "time", _Clock(UTC_NOW))
    ad = _adapter(server_now=UTC_NOW + BROKER, tick_time=0, bar_epoch=UTC_NOW)
    with pytest.raises(A.AdapterError, match="no server time"):
        asyncio.run(ad.candles("EURUSD", "M5", 1))


def test_limits_come_from_config():
    cfg = json.loads((A.ROOT / "config" / "live.json").read_text())
    assert cfg["max_tick_age_s"] == 5 and cfg["max_server_offset_h"] == 14


# --- C1 gap: tick() itself must fail closed, so market_order, margin_for and sizing all inherit the check ---
def _offset_known_adapter(monkeypatch, tick_time):
    monkeypatch.setattr(A, "time", _Clock(UTC_NOW))
    server_now = UTC_NOW + BROKER
    ad = _adapter(server_now=server_now, tick_time=tick_time, bar_epoch=server_now)
    ad._server_offset = BROKER                  # the offset was already computed this cycle
    return ad


def test_tick_refuses_a_stale_tick(monkeypatch):
    ad = _offset_known_adapter(monkeypatch, tick_time=UTC_NOW + BROKER - 120)
    with pytest.raises(A.AdapterError, match="stale"):
        ad.tick("EURUSD")


def test_tick_returns_a_fresh_tick(monkeypatch):
    ad = _offset_known_adapter(monkeypatch, tick_time=UTC_NOW + BROKER - 1)
    assert ad.tick("EURUSD") == {"bid": 1.1, "ask": 1.1001}


def test_margin_for_refuses_a_stale_tick_and_never_asks_the_broker(monkeypatch):
    ad = _offset_known_adapter(monkeypatch, tick_time=UTC_NOW + BROKER - 120)
    asked = []
    ad.mt5.ORDER_TYPE_BUY, ad.mt5.ORDER_TYPE_SELL = 0, 1
    ad.mt5.order_calc_margin = lambda *a: asked.append(a) or 1.0
    with pytest.raises(A.AdapterError, match="stale"):
        ad.margin_for("EURUSD", "BUY", 0.1)
    assert asked == []
