"""Audit C2 (timeouts): a synchronous MT5 call that hangs fails closed instead of blocking the cycle."""
import time

import pytest

from algolab.live import adapter as A


@pytest.fixture
def ad(monkeypatch):
    monkeypatch.setattr(A, "_limits", lambda: {"mt5_call_timeout_s": 0.2, "max_tick_age_s": 5,
                                               "max_server_offset_h": 14})
    return A.Mt5Adapter.__new__(A.Mt5Adapter)


def test_a_normal_synchronous_call_returns_its_value(ad):
    assert ad._sync(lambda x, y=0: x + y, 2, y=3) == 5


def test_a_hung_call_fails_closed_with_the_check_positions_warning(ad):
    def hung():
        time.sleep(1.0)
        return "late"
    with pytest.raises(A.AdapterError, match="timed out.*check positions and orders"):
        ad._sync(hung)


def test_a_hung_call_does_not_block_later_calls(ad):
    def hung():
        time.sleep(1.0)
    with pytest.raises(A.AdapterError):
        ad._sync(hung)
    assert ad._sync(lambda: "next") == "next"
