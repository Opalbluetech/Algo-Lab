"""Server time without time_current: the reference tick is cross-checked against the configured offset, the
traded symbol's tick must fit the derived server time, and the feed health report never sleeps."""
import asyncio
import types

import pytest

from algolab.live import adapter as A

UTC_NOW = 1_700_000_000
BROKER = 3 * 3600


class _Clock:
    def __init__(self, t):
        self.t = t

    def time(self):
        return self.t


def _mt5(ref_time, sym_time, connected=True, fallback_h=3):
    ref = types.SimpleNamespace(bid=1.0, ask=1.0, time=ref_time)
    sym = types.SimpleNamespace(bid=1.0, ask=1.0, time=sym_time)
    rates = [{"time": sym_time, "open": 1.0, "high": 1.2, "low": 0.9, "close": 1.1}]

    def tick(symbol):
        return ref if symbol == "BTCUSD" else sym

    return types.SimpleNamespace(
        symbol_select=lambda *a, **k: True,
        symbol_info_tick=tick,
        terminal_info=lambda: types.SimpleNamespace(connected=connected),
        copy_rates_from_pos=lambda *a, **k: rates,
        last_error=lambda: (0, "ok"),
        **{f"TIMEFRAME_{t}": 1 for t in A.TIMEFRAMES},
    )


def _adapter(mt5):
    ad = A.Mt5Adapter()
    ad.mt5 = mt5
    return ad


@pytest.fixture
def config_says_three(monkeypatch):
    monkeypatch.setattr(A, "time_settings", lambda: {"reference_symbol": "BTCUSD", "fallback_offset_s": 3 * 3600})


def test_reference_matching_config_is_used_and_cached(monkeypatch, config_says_three):
    monkeypatch.setattr(A, "time", _Clock(UTC_NOW))
    ad = _adapter(_mt5(ref_time=UTC_NOW + BROKER, sym_time=UTC_NOW + BROKER))
    assert asyncio.run(ad.ensure_server_offset()) == BROKER
    assert "matches config" in ad._offset_source
    assert ad.server_now() == UTC_NOW + BROKER


def test_frozen_reference_falls_back_to_config(monkeypatch, config_says_three):
    # A tick two hours old on a UTC+3 broker reads as +1 h. It must not be trusted.
    monkeypatch.setattr(A, "time", _Clock(UTC_NOW))
    ad = _adapter(_mt5(ref_time=UTC_NOW + 3600, sym_time=UTC_NOW + 3600))
    assert asyncio.run(ad.ensure_server_offset()) == BROKER
    assert "+1.00 h" in ad._offset_source


def test_dst_change_not_in_config_fails_closed_on_the_traded_symbol(monkeypatch, config_says_three):
    # Broker moved to +4 h, config still says +3 h. The fresh traded tick does not fit the configured offset.
    monkeypatch.setattr(A, "time", _Clock(UTC_NOW))
    ad = _adapter(_mt5(ref_time=UTC_NOW + 4 * 3600, sym_time=UTC_NOW + 4 * 3600))
    with pytest.raises(A.AdapterError, match="wrong offset"):
        asyncio.run(ad.candles("EURUSD", "M5", 1))


def test_disconnected_terminal_fails_closed(monkeypatch, config_says_three):
    monkeypatch.setattr(A, "time", _Clock(UTC_NOW))
    ad = _adapter(_mt5(ref_time=UTC_NOW + BROKER, sym_time=UTC_NOW + BROKER, connected=False))
    with pytest.raises(A.AdapterError, match="not connected"):
        asyncio.run(ad.ensure_server_offset())


def test_feed_health_reports_frozen_symbol_without_sleeping(monkeypatch, config_says_three):
    monkeypatch.setattr(A, "time", _Clock(UTC_NOW))
    slept = []
    monkeypatch.setattr(A.time, "sleep", lambda s: slept.append(s), raising=False)
    ad = _adapter(_mt5(ref_time=UTC_NOW + BROKER, sym_time=UTC_NOW + BROKER - 2 * 3600))
    problems = asyncio.run(ad.feed_health(["EURUSD"]))
    assert problems and "EURUSD" in problems[0]
    assert slept == []


def test_feed_health_is_empty_when_healthy(monkeypatch, config_says_three):
    monkeypatch.setattr(A, "time", _Clock(UTC_NOW))
    ad = _adapter(_mt5(ref_time=UTC_NOW + BROKER, sym_time=UTC_NOW + BROKER))
    assert asyncio.run(ad.feed_health(["EURUSD"])) == []


def test_time_current_is_no_longer_called(monkeypatch, config_says_three):
    monkeypatch.setattr(A, "time", _Clock(UTC_NOW))
    mt5 = _mt5(ref_time=UTC_NOW + BROKER, sym_time=UTC_NOW + BROKER)
    mt5.time_current = lambda: (_ for _ in ()).throw(AssertionError("time_current must not be used"))
    ad = _adapter(mt5)
    df = asyncio.run(ad.candles("EURUSD", "M5", 1))
    assert df.index[0].timestamp() == UTC_NOW
