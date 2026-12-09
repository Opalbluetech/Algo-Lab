"""Audit A11: the pip size for gold is not the forex default (0.0001)."""
import pytest

from algolab.framework import ForexSymbol


def test_gold_pip_is_not_the_forex_default():
    assert ForexSymbol("XAUUSD").pip == pytest.approx(0.1)


def test_forex_pips_are_unchanged():
    assert ForexSymbol("EURUSD").pip == pytest.approx(0.0001)
    assert ForexSymbol("USDJPY").pip == pytest.approx(0.01)
