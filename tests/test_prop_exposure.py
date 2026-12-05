"""Open exposure fed to the flat prop rules (plan 6.7): lots, stop risk and the position count."""
import pandas as pd
import pytest

from algolab.framework.prop import PropRules, guard_from_config, load_prop_config
from algolab.live import framework_runner as FR
from algolab.live.adapter import AdapterError


class FakeAd:
    """Prices are mids. USDJPY 150 on a USD account: 1 JPY = 1/150 USD."""
    def __init__(self, prices=None):
        self.prices = {"USDJPY": 150.0} if prices is None else prices

    def symbol_info(self, sym):
        return {"contract_size": 100000.0, "volume_min": 0.01, "volume_step": 0.01, "volume_max": 100.0,
                "digits": 5}

    def account_currency(self):
        return "USD"

    def tick(self, sym):
        if sym not in self.prices:
            raise AdapterError(f"no price for {sym}")
        return {"bid": self.prices[sym], "ask": self.prices[sym]}


def test_open_exposure_counts_lots_and_stop_risk_of_tracked_positions():
    tracked = {
        1: {"ticket": 1, "symbol": "EURUSD", "volume": 0.10, "entry": 1.1000, "sl": 1.0990},     # 10 pips
        2: {"ticket": 2, "symbol": "EURUSD", "volume": 0.20, "group_id": "g1", "entry": 1.1}, # priced by group
        3: {"ticket": 3, "symbol": "USDJPY", "volume": 0.05,
            "trade": {"entry": -150.0, "broker_sl": -149.5}},                                # mirrored SELL
    }
    risk, lots, n = FR.open_exposure(FakeAd(), tracked, {}, "USD")
    assert n == 3
    assert lots == pytest.approx(0.35)
    # EURUSD: 0.001 x 0.10 x 100000 = 10.0 ; USDJPY: 0.5 x 0.05 x 100000 / 150 = 16.67
    assert risk == pytest.approx(10.0 + 0.5 * 0.05 * 100000 / 150)


def test_unknown_conversion_makes_the_open_risk_infinite():
    tracked = {1: {"ticket": 1, "symbol": "EURGBP", "volume": 0.1, "entry": 1.1, "sl": 1.09}}
    risk, _, _ = FR.open_exposure(FakeAd(prices={}), tracked, {}, "USD")
    assert risk == float("inf")


def test_unknown_broker_error_is_infinite_risk(monkeypatch):
    class Broken(FakeAd):
        def symbol_info(self, sym):
            raise AdapterError("no spec")
    tracked = {1: {"ticket": 1, "symbol": "EURUSD", "volume": 0.1, "entry": 1.1, "sl": 1.09}}
    assert FR.open_exposure(Broken(), tracked, {}, "USD")[0] == float("inf")


def _complete_prop_cfg(**kw):
    cfg = {**load_prop_config(), "enabled": True, "drawdown_type": "static", "drawdown_basis": "equity",
           "max_drawdown_pct": 10.0, "allowed_instruments": ["EURUSD", "XAUUSD"]}
    cfg.update(kw)
    return cfg


def test_news_blackout_window_blocks_an_entry_through_the_real_guard():
    cfg = _complete_prop_cfg()
    cfg["news"] = {**cfg["news"], "blackout": []}
    guard = guard_from_config(cfg, None)
    assert guard.r is not None, guard.incomplete
    now = pd.Timestamp("2026-12-07 14:00")
    window = [(now - pd.Timedelta(minutes=5), now + pd.Timedelta(minutes=5))]
    ok, why = guard.check_entry(now, 10_000.0, 0, 0.0, symbol="EURUSD", news_windows=window)
    assert not ok and "news" in why
    ok, _ = guard.check_entry(now, 10_000.0, 0, 0.0, symbol="EURUSD", news_windows=[])
    assert ok


def test_instrument_outside_the_list_is_refused_through_the_real_guard():
    guard = guard_from_config(_complete_prop_cfg(), None)
    ok, why = guard.check_entry(pd.Timestamp("2026-12-08 10:00"), 10_000.0, 0, 0.0, symbol="GBPUSD")
    assert not ok and "allowed_instruments" in why


def test_run_gates_returns_the_first_failure_and_skips_the_rest():
    calls = []

    def ok_check(name):
        return lambda: (calls.append(name) or True, "ok")

    def failing(name, why):
        return lambda: (calls.append(name) and False, why)

    assert FR.run_gates([ok_check("a"), failing("b", "bot gate: spread"), ok_check("c")]) == \
        (False, "bot gate: spread")
    assert calls == ["a", "b"]                 # the prop check (c) never runs after a failure
    assert FR.run_gates([]) == (True, "ok")
    assert FR.run_gates([ok_check("x")]) == (True, "ok")
