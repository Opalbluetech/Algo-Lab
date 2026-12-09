"""Audit A5: journal R is the broker P&L over the planned money risk, not over a price distance.
A -1R loss must read -1.0 on EURUSD and on USDJPY (the old formula gave -20000 and -200 for the same loss)."""
import pytest

from algolab.live import framework_runner as FR
from algolab.live.adapter import AdapterError
from algolab.ops import journal


class Ad:
    def __init__(self, rates=None):
        self.rates = rates or {}

    def symbol_info(self, sym):
        return {"contract_size": 100_000.0}

    def tick(self, sym):
        if sym in self.rates:
            return {"bid": self.rates[sym], "ask": self.rates[sym]}
        raise AdapterError(f"no tick for {sym}")

    def account_currency(self):
        return "USD"


def test_r_is_pnl_over_planned_risk_money():
    journal.record_open(source="framework", strategy="ocl", symbol="EURUSD", side="BUY", ticket=1,
                        lots=0.1, entry=1.10, sl=1.09, tp=None, risk=100.0)
    ev = journal.record_close({"strategy": "ocl", "symbol": "EURUSD", "reason": "SL",
                               "price": 1.09, "ticket": 1, "pnl": -100.0})
    assert ev["r"] == pytest.approx(-1.0)


def test_usdjpy_full_stop_loss_is_minus_one_r_too():
    risk = FR._planned_risk_money(Ad(rates={"USDJPY": 150.0}), "USDJPY", 150.0, 149.0, 0.1, "USD")
    assert risk == pytest.approx(0.1 * 100_000 / 150.0)          # 1.00 yen x 0.1 lots, in USD
    journal.record_open(source="framework", strategy="ocl", symbol="USDJPY", side="BUY", ticket=2,
                        lots=0.1, entry=150.0, sl=149.0, tp=None, risk=risk)
    ev = journal.record_close({"strategy": "ocl", "symbol": "USDJPY", "reason": "SL",
                               "price": 149.0, "ticket": 2, "pnl": -risk})
    assert ev["r"] == pytest.approx(-1.0)


def test_without_planned_risk_r_is_unknown_not_a_price_ratio():
    journal.record_open(source="framework", strategy="ocl", symbol="EURUSD", side="BUY", ticket=3,
                        lots=0.1, entry=1.10, sl=1.09, tp=None)
    ev = journal.record_close({"strategy": "ocl", "symbol": "EURUSD", "reason": "SL",
                               "price": 1.09, "ticket": 3, "pnl": -100.0})
    assert ev["r"] is None


def test_unknown_conversion_gives_no_planned_risk():
    assert FR._planned_risk_money(Ad(rates={}), "EURGBP", 0.85, 0.84, 0.1, "USD") is None
