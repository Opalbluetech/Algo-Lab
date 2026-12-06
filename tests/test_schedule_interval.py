"""Plan 6.11: the framework cycle refuses to run when its interval and the LTF length differ."""
import asyncio

import pytest

from algolab.framework import schedule as S


def cfg(**over):
    base = {"enabled": True, "timeframe": "M5", "cycle_interval_minutes": 5,
            "strategies": [{"type": "seq_ocl", "enabled": True, "params": {"ltf": "M5"}}]}
    base.update(over)
    return base


def test_matching_interval_and_ltf_is_fine():
    S.check_interval(cfg(), env={})
    S.check_interval(cfg(), env={"ALGOLAB_CYCLE_MINUTES": "5"})


def test_the_timer_at_a_different_interval_is_refused():
    with pytest.raises(S.IntervalMismatch, match="interval_ltf_mismatch.*every 15 min"):
        S.check_interval(cfg(), env={"ALGOLAB_CYCLE_MINUTES": "15"})


def test_a_config_interval_that_differs_from_the_ltf_is_refused():
    with pytest.raises(S.IntervalMismatch, match="interval_ltf_mismatch.*LTF"):
        S.check_interval(cfg(cycle_interval_minutes=15), env={})


def test_an_enabled_strategy_on_another_ltf_is_refused():
    c = cfg(strategies=[{"type": "seq_ocl", "enabled": True, "params": {"ltf": "M1"}}])
    with pytest.raises(S.IntervalMismatch, match="LTF \\[1, 5\\]"):
        S.check_interval(c, env={})


def test_a_disabled_strategy_on_another_ltf_does_not_count():
    c = cfg(strategies=[{"type": "seq_ocl", "enabled": False, "params": {"ltf": "M1"}}])
    S.check_interval(c, env={})


def test_a_missing_interval_fails_closed_when_the_framework_is_on():
    c = cfg()
    del c["cycle_interval_minutes"]
    with pytest.raises(S.IntervalMismatch, match="not set"):
        S.check_interval(c, env={})


def test_nothing_is_checked_while_the_framework_is_off():
    S.check_interval({"enabled": False, "timeframe": "M1", "cycle_interval_minutes": None}, env={})


def test_the_framework_cycle_refuses_before_touching_mt5(monkeypatch):
    from algolab.live import pipeline as P
    touched = []

    class Adapter:
        def __init__(self):
            touched.append("adapter")

    monkeypatch.setattr(P, "load_config", lambda: cfg(cycle_interval_minutes=15))
    monkeypatch.setattr(P, "Mt5Adapter", Adapter)
    with pytest.raises(S.IntervalMismatch):
        asyncio.run(P.framework_cycle())
    assert touched == []
