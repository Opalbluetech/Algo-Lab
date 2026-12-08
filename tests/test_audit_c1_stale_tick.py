"""Audit C1: bar times are converted to UTC with a calibrated broker offset, and a stale or disconnected feed
fails closed. The MT5 package has no server-clock call, so the offset comes from the reference tick (or the
configured fallback while that tick is stale). Nothing sleeps."""
import asyncio
import types

import pandas as pd
import pytest

from algolab.live import adapter as A

UTC_NOW = 1_700_000_000
BROKER = 2 * 3600
LIMITS = {"max_tick_age_s": 5.0, "max_server_offset_s": 14 * 3600.0, "mt5_call_timeout_s": 5.0,
          "reference_symbol": "EURUSD", "server_utc_offset_hours": 2.0, "reference_stale_s": 300.0}


class _Clock:
    def __init__(self, t):
        self.t = t

    def time(self):
        return self.t


def _adapter(ticks: dict, bar_epoch: float, connected=True):
    """ticks: symbol -> tick time (broker epoch). A missing symbol returns no tick."""
    def tick(sym, *a, **k):
        if sym not in ticks:
            return None
        return types.SimpleNamespace(bid=1.1, ask=1.1001, time=ticks[sym])
    rates = [{"time": bar_epoch, "open": 1.0, "high": 1.2, "low": 0.9, "close": 1.1}]
    mt5 = types.SimpleNamespace(
        symbol_select=lambda *a, **k: True,
        symbol_info_tick=tick,
        terminal_info=lambda: types.SimpleNamespace(connected=connected),
        copy_rates_from_pos=lambda *a, **k: rates,
        last_error=lambda: (0, "ok"),
        **{f"TIMEFRAME_{t}": 1 for t in A.TIMEFRAMES},
    )
    ad = A.Mt5Adapter()
    ad.mt5 = mt5
    return ad


@pytest.fixture
def clock(monkeypatch):
    monkeypatch.setattr(A, "time", _Clock(UTC_NOW))
    monkeypatch.setattr(A, "_limits", lambda: dict(LIMITS))


def test_fresh_reference_tick_calibrates_the_offset(clock):
    ad = _adapter({"EURUSD": UTC_NOW + BROKER}, bar_epoch=UTC_NOW + BROKER)
    assert asyncio.run(ad.refresh_server_offset()) == BROKER
    assert ad.server_now() == UTC_NOW + BROKER


def test_offset_is_rounded_to_fifteen_minutes(clock):
    ad = _adapter({"EURUSD": UTC_NOW + BROKER + 400}, bar_epoch=UTC_NOW + BROKER)
    assert asyncio.run(ad.refresh_server_offset()) == BROKER


def test_stale_reference_tick_uses_the_configured_fallback(clock, monkeypatch):
    # a Friday tick about 2 days old must not set the offset
    ad = _adapter({"EURUSD": UTC_NOW + BROKER - 2 * 86400}, bar_epoch=UTC_NOW)
    monkeypatch.setattr(A, "_limits", lambda: {**LIMITS, "server_utc_offset_hours": 3.0})
    assert asyncio.run(ad.refresh_server_offset()) == 3 * 3600


def test_missing_reference_tick_uses_the_configured_fallback(clock):
    ad = _adapter({}, bar_epoch=UTC_NOW)
    assert asyncio.run(ad.refresh_server_offset()) == BROKER


def test_candles_are_stamped_in_utc(clock):
    ad = _adapter({"EURUSD": UTC_NOW + BROKER}, bar_epoch=UTC_NOW + BROKER)
    df = asyncio.run(ad.candles("EURUSD", "M5", 1))
    assert df.index[0] == pd.Timestamp(UTC_NOW, unit="s")


def test_a_frozen_symbol_tick_fails_closed(clock):
    # the reference is fresh, but EURUSD itself is ten minutes behind server time
    ad = _adapter({"EURUSD": UTC_NOW + BROKER, "GBPUSD": UTC_NOW + BROKER - 600}, bar_epoch=UTC_NOW)
    ad._server_offset = BROKER
    assert asyncio.run(ad.feed_health(["GBPUSD"])) != []
    with pytest.raises(A.AdapterError, match="feed not healthy"):
        asyncio.run(ad.candles("GBPUSD", "M5", 1))


def test_a_disconnected_terminal_fails_closed(clock):
    ad = _adapter({"EURUSD": UTC_NOW + BROKER}, bar_epoch=UTC_NOW + BROKER, connected=False)
    with pytest.raises(A.AdapterError, match="not connected"):
        asyncio.run(ad.candles("EURUSD", "M5", 1))


def test_an_uncalibrated_clock_refuses_to_give_server_time():
    with pytest.raises(A.AdapterError, match="not calibrated"):
        A.Mt5Adapter().server_now()


def test_an_offset_beyond_fourteen_hours_fails_closed(clock, monkeypatch):
    monkeypatch.setattr(A, "_limits", lambda: {**LIMITS, "server_utc_offset_hours": 15.0})
    ad = _adapter({}, bar_epoch=UTC_NOW)
    with pytest.raises(A.AdapterError, match="outside the limit"):
        asyncio.run(ad.refresh_server_offset())


def test_limits_come_from_config():
    import json
    cfg = json.loads((A.ROOT / "config" / "live.json").read_text())
    assert cfg["max_tick_age_s"] == 5 and cfg["max_server_offset_h"] == 14
    assert cfg["reference_symbol"] and cfg["reference_stale_s"] == 300
    assert "server_utc_offset_hours" in cfg
