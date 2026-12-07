"""The automation switch: off by default, on from Start, off from Stop, and the pipeline obeys it before anything
else. Every state file goes to a temp folder."""
import pytest

from algolab.dashboard import control
from algolab.live import pipeline as P
from algolab.ops import automation
from algolab.ops import state as st


@pytest.fixture
def state(tmp_path, monkeypatch):
    folder = tmp_path / "state"
    folder.mkdir()
    monkeypatch.setattr(st, "STATE_DIR", folder)
    return folder


def test_off_when_nothing_was_set(state):
    assert automation.is_enabled() is False


def test_an_unreadable_switch_is_off(state):
    (state / automation.FILE).write_text("{not json")
    assert automation.is_enabled() is False


def test_start_turns_it_on_and_stop_turns_it_off(state):
    control.start_algo()
    assert automation.is_enabled() is True
    assert control.algo_status()["automation"] is True
    control.stop_algo()
    assert automation.is_enabled() is False
    assert st.kill_switch_on()          # stop also blocks orders at once


def test_the_pipeline_does_nothing_while_automation_is_off(state, monkeypatch):
    def must_not_run():
        raise AssertionError("the live cycle ran while automation was off")
    monkeypatch.setattr(P, "framework_cycle", must_not_run)
    assert P.main([]) == 0
    assert not (state / "framework.lock").exists()


def test_the_pipeline_runs_when_automation_is_on(state, monkeypatch):
    ran = []

    async def fake_cycle():
        ran.append(True)
        return {}

    monkeypatch.setattr(P, "framework_cycle", fake_cycle)
    automation.set_enabled(True, "test")
    assert P.main([]) == 0
    assert ran == [True]
