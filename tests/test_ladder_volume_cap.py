"""Regression (found in the end-to-end replay): a symbol spec with no volume_max capped every ladder order at 0 lots
and the entries were dropped without a word. The replay now reports a maximum, and the runner fails closed."""
import logging
import types

from algolab.framework import replay as R
from algolab.live import framework_runner as FR


class Ad:
    def __init__(self, info):
        self._info = info

    def symbol_info(self, sym):
        return dict(self._info)

    def account_currency(self):
        return "USD"


def personal():
    return types.SimpleNamespace(aggressive_share_pct=60.0, per_cycle_loss_ceiling_pct=0.5,
                                 per_order_max_loss_pct=0.4)


def base_info(**over):
    info = {"contract_size": 100000.0, "volume_min": 0.01, "volume_step": 0.01, "digits": 5, "trade_mode": 4,
            "volume_max": 100.0}
    info.update(over)
    return info


def test_the_replay_spec_reports_a_maximum_volume():
    sim = R.SimBroker.__new__(R.SimBroker)
    assert R.SimBroker.symbol_info(sim, "EURUSD")["volume_max"] > 0


def test_a_spec_without_a_maximum_volume_runs_no_ladder_and_says_so(caplog):
    info = base_info()
    del info["volume_max"]
    with caplog.at_level(logging.ERROR):
        ctx = FR._ladder_context(Ad(info), "EURUSD", personal(), 10000.0, "USD", 2.5, 1000.0, atr_multiplier=1.0)
    assert ctx is None
    assert any("volume_max unknown" in r.getMessage() for r in caplog.records)


def test_a_spec_with_a_zero_maximum_is_treated_the_same():
    ctx = FR._ladder_context(Ad(base_info(volume_max=0.0)), "EURUSD", personal(), 10000.0, "USD", 2.5, 1000.0, atr_multiplier=1.0)
    assert ctx is None


def test_a_known_maximum_is_used_as_the_cap():
    ctx = FR._ladder_context(Ad(base_info(volume_max=50.0)), "EURUSD", personal(), 10000.0, "USD", 2.5, 1000.0, atr_multiplier=1.0)
    assert ctx is not None and ctx.spec.max_lots == 50.0
