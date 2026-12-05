"""Sizing for the seq_* strategies (plan 6.4, Phase 5).

Hand-calculated acceptance cases are written out below. The runner's sizer must use the same function as the
replay (both go through framework_runner.make_sizer), so the sizer tests go through make_sizer too."""
import pytest

from algolab.live import framework_runner as FR
from algolab.live.sizing import lots_for_stop


def lots(equity=10_000, risk=0.005, stop=0.0050, rate=1.0, contract=100_000, step=0.01, min_lot=0.01,
         max_lots=100.0):
    return lots_for_stop(equity, risk, stop, rate, contract, step, min_lot, max_lots)


# ---- hand-calculated acceptance cases (plan 6.4) ----

def test_eurusd_case():
    # risk = 10 000 x 0.5 % = 50 USD. Loss per lot = 0.0050 x 100 000 x 1.0 = 500 USD.
    # 50 / 500 = 0.10 lot.
    got, why = lots(equity=10_000, risk=0.005, stop=0.0050, rate=1.0, contract=100_000)
    assert why is None and got == pytest.approx(0.10)


def test_xauusd_case():
    # risk = 50 USD. Loss per lot = 2.50 x 100 oz x 1.0 = 250 USD. 50 / 250 = 0.20 lot.
    got, why = lots(equity=10_000, risk=0.005, stop=2.50, rate=1.0, contract=100, step=0.01, min_lot=0.01)
    assert why is None and got == pytest.approx(0.20)


def test_usdjpy_case_converts_through_the_account_rate():
    # Quote currency JPY, account USD, USDJPY = 150, so rate = 1 / 150.
    # Loss per lot = 0.50 x 100 000 JPY = 50 000 JPY = 50 000 / 150 = 333.33 USD. 50 / 333.33 = 0.15 lot.
    got, why = lots(equity=10_000, risk=0.005, stop=0.50, rate=1 / 150, contract=100_000)
    assert why is None and got == pytest.approx(0.15)


# ---- rounding, minimum, cap and refusal ----

def test_rounds_down_to_the_lot_step_never_up():
    # 2567 x 1 % = 25.67 USD. Loss per lot at 0.001 = 100 USD. 0.2567 lot rounds DOWN to 0.25.
    got, why = lots(equity=2567, risk=0.01, stop=0.001, rate=1.0, contract=100_000)
    assert why is None and got == pytest.approx(0.25)


def test_below_the_minimum_lot_is_refused():
    # 5 USD risk, loss per lot at 0.0100 = 1 000 USD: 0.005 lot, below the 0.01 minimum.
    got, why = lots(equity=1_000, risk=0.005, stop=0.0100, rate=1.0, contract=100_000)
    assert got == 0.0 and why == "below_min_lot"


def test_broker_max_caps_the_lots():
    got, why = lots(equity=1_000_000, risk=0.005, stop=0.0050, max_lots=0.5)
    assert why is None and got == pytest.approx(0.5)


@pytest.mark.parametrize("kwargs", [dict(stop=0.0), dict(stop=-0.001), dict(rate=0.0), dict(contract=0)])
def test_invalid_inputs_are_refused_fail_closed(kwargs):
    got, why = lots(**kwargs)
    assert got == 0.0 and why == "invalid sizing inputs"


# ---- the runner's sizer uses the sizing stop and the same function ----

class FakeAd:
    def symbol_info(self, sym):
        return {"contract_size": 100_000, "volume_min": 0.01, "volume_step": 0.01, "volume_max": 50.0,
                "digits": 5}

    def tick(self, sym):
        return {"bid": 1.1000, "ask": 1.1001}

    def margin_for(self, sym, side, lots):
        return 1.0 * lots

    def free_margin(self):
        return 10_000.0


CFG = {"risk_per_trade": 0.005, "max_lots": 5.0, "max_margin_use": 0.5}


def test_runner_sizer_sizes_a_seq_signal_from_its_sizing_stop():
    plan = FR.make_sizer(FakeAd(), 10_000, CFG)({"symbol": "EURUSD", "side": "BUY", "sizing_stop": 0.0050,
                                                 "atr": 0.0030})
    assert plan["lots"] == pytest.approx(0.10)
    assert plan["sl"] == pytest.approx(1.1001 - 0.0050, abs=1e-5)     # stop at the sizing distance
    assert plan["tp"] == 0.0                                           # exit is set by the group/exit rules


def test_runner_sizer_skips_a_seq_signal_with_no_sizing_stop():
    plan = FR.make_sizer(FakeAd(), 10_000, CFG)({"symbol": "EURUSD", "side": "BUY", "sizing_stop": None,
                                                 "atr": None})
    assert plan["skip"].startswith("no sizing stop")


def test_runner_sizer_keeps_the_old_path_for_other_strategies():
    plan = FR.make_sizer(FakeAd(), 10_000, CFG)({"symbol": "EURUSD", "side": "BUY", "sl_dist": 0.0050,
                                                 "tp_dist": 0.0150})
    assert plan["lots"] == pytest.approx(0.10) and plan["tp"] > 0
