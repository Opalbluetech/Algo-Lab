"""Audit A6: planned open risk is priced at each child's broker stop, not at the HTF low.
The broker stop sits beyond the HTF low by the sizing buffer (broker_stop), so the HTF-low distance understated the
risk (repro: 20.0 pips counted, 25.5 pips at the broker). A child with no recorded stop makes the risk unknown
(fail closed)."""
import pytest

from algolab.framework.protect import Protection
from algolab.framework.strategies.ladder.group import PositionGroup
from algolab.framework.strategies.seq.stops import broker_stop
from algolab.live import framework_runner as FR
from algolab.live.adapter import AdapterError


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


def _group(lots=0.1, price=1.10, stop=1.0895, htf_low=1.0900):
    g = PositionGroup(group_id="g1", symbol="EURUSD", htf_low=htf_low, protection=Protection(), pip=0.0001,
                      ltf="M5")
    g.add_fill(ticket=1, lots=lots, price=price, stop=stop)
    return g


def test_planned_risk_uses_each_childs_broker_stop():
    g = _group(lots=0.1, price=1.10, stop=1.0895)            # 5 pips below the HTF low 1.0900
    # (1.10 - 1.0895) x 0.1 x 100000 = 105 USD; the HTF-low distance would give 100 USD
    assert FR.open_planned_risk(Ad(rates={"EURUSD": 1.1}), {g.group_id: g}, "USD") == pytest.approx(105.0)


def test_planned_risk_is_the_broker_stop_for_the_real_buffer():
    stop = broker_stop(1.10, 1.09, buffer_pct=0.05)           # the stop the ladder actually sends
    g = _group(lots=0.2, price=1.10, stop=stop, htf_low=1.09)
    expected = (1.10 - stop) * 0.2 * 100_000
    assert FR.open_planned_risk(Ad(rates={"EURUSD": 1.1}), {g.group_id: g}, "USD") == pytest.approx(expected)
    assert expected > (1.10 - 1.09) * 0.2 * 100_000           # beyond the HTF low, so more than the old figure


def test_child_without_a_stop_makes_the_open_risk_infinite():
    g = _group(stop=None)
    assert FR.open_planned_risk(Ad(rates={"EURUSD": 1.1}), {g.group_id: g}, "USD") == float("inf")


def test_child_with_a_stop_above_its_entry_makes_the_open_risk_infinite():
    g = _group(price=1.10, stop=1.11)
    assert FR.open_planned_risk(Ad(rates={"EURUSD": 1.1}), {g.group_id: g}, "USD") == float("inf")


def test_the_broker_stop_survives_a_restart():
    g = _group(stop=1.0895)
    again = PositionGroup.from_dict(g.to_dict())
    assert again.children[0].stop == pytest.approx(1.0895)
    assert FR.open_planned_risk(Ad(rates={"EURUSD": 1.1}), {again.group_id: again}, "USD") == pytest.approx(105.0)
