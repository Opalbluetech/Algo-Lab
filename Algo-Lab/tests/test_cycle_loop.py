"""Start runs cycles until the kill switch comes on or automation is turned off. A failed cycle ends the loop.
Everything runs in a temporary state folder; no broker call is made (run_once is replaced)."""
import pytest

from algolab.dashboard import control
from algolab.live import pipeline
from algolab.ops import automation
from algolab.ops import state as st


@pytest.fixture
def state(tmp_path, monkeypatch):
    d = tmp_path / "state"
    d.mkdir()
    monkeypatch.setattr(st, "STATE_DIR", d)
    automation.set_enabled(True, "test")
    return d


def test_loop_keeps_running_cycles_until_the_kill_switch(state, monkeypatch):
    runs = []

    def fake_once():
        runs.append(1)
        if len(runs) == 3:
            st.engage_kill("drawdown limit hit")
        return 0

    monkeypatch.setattr(pipeline, "run_once", fake_once)
    assert pipeline.run_loop(60, sleep=lambda s: None) == 0
    assert len(runs) == 3


def test_stop_during_the_pause_ends_the_loop_without_another_cycle(state, monkeypatch):
    runs = []
    monkeypatch.setattr(pipeline, "run_once", lambda: runs.append(1) or 0)

    def press_stop(seconds):
        automation.set_enabled(False, "dashboard stop")

    assert pipeline.run_loop(300, sleep=press_stop) == 0
    assert len(runs) == 1


def test_a_failed_cycle_ends_the_loop(state, monkeypatch):
    runs = []
    monkeypatch.setattr(pipeline, "run_once", lambda: runs.append(1) or 1)
    assert pipeline.run_loop(60, sleep=lambda s: None) == 1
    assert len(runs) == 1


def test_the_pause_checks_the_flags_every_few_seconds(state):
    steps = []
    pipeline._pause(12, sleep=steps.append)
    assert steps == [pipeline.CYCLE_CHECK_SECONDS, pipeline.CYCLE_CHECK_SECONDS, 2]


def test_start_launches_the_loop_with_the_configured_pause(state, tmp_path, monkeypatch):
    launched = []

    class FakeProc:
        pid = 4242

    monkeypatch.setattr(control, "ROOT", tmp_path)            # no config/dashboard.json here: default pause
    monkeypatch.setattr(control, "ensure_mt5", lambda: "running")
    monkeypatch.setattr(control.subprocess, "Popen", lambda cmd, **kw: launched.append(cmd) or FakeProc())
    out = control.start_cycle()
    assert out["started"] is True
    assert launched[0][-3:] == ["--loop", "--pause", "300"]
