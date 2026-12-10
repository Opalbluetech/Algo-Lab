"""The kill switch must measure trading results, even when the account's starting balance is itself a balance deal.

On a demo account the starting balance is booked as a deposit. Removing all net deposits from equity left a
P&L figure near zero, which was then compared with an equity peak and tripped the 15% drawdown kill at once."""
import pytest

from algolab.ops import risk

LIMITS = {"max_drawdown_kill": 0.15, "max_daily_loss": 0.03}


def test_starting_balance_booked_as_deposit_does_not_trip_the_kill(isolated_state):
    # first look at a 100000 demo account whose balance deal is 100000
    ok, why, breach = risk.check_limits(100_000.0, LIMITS, net_deposits=100_000.0)
    assert ok and not breach, why
    ok, why, breach = risk.check_limits(100_000.0, LIMITS, net_deposits=100_000.0)
    assert ok and not breach, why


def test_a_real_loss_after_the_starting_balance_still_breaches(isolated_state):
    risk.check_limits(100_000.0, LIMITS, net_deposits=100_000.0)
    ok, why, breach = risk.check_limits(84_000.0, LIMITS, net_deposits=100_000.0)
    assert not ok and breach and "drawdown" in why


def test_a_deposit_after_the_baseline_is_not_a_gain_or_a_loss(isolated_state):
    risk.check_limits(100_000.0, LIMITS, net_deposits=100_000.0)       # baseline
    ok, why, breach = risk.check_limits(150_000.0, LIMITS, net_deposits=150_000.0)
    assert ok and not breach, why
    # a 15% loss on the 100000 trading capital still breaches, with the deposit in the account
    ok, why, breach = risk.check_limits(134_000.0, LIMITS, net_deposits=150_000.0)
    assert not ok and breach and "drawdown" in why


def test_a_withdrawal_after_the_baseline_is_not_a_loss(isolated_state):
    risk.check_limits(100_000.0, LIMITS, net_deposits=100_000.0)       # baseline
    ok, why, breach = risk.check_limits(90_000.0, LIMITS, net_deposits=90_000.0)
    assert ok and not breach, why


def test_adjusted_equity_removes_only_flows_since_the_baseline():
    assert risk.adjusted_equity(100_000.0, 100_000.0, 100_000.0) == pytest.approx(100_000.0)
    assert risk.adjusted_equity(9_000.0, -1_000.0) == pytest.approx(10_000.0)      # default baseline 0
