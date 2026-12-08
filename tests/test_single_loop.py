"""Only one cycle loop may run. A second `--loop` exits at once, and the dashboard's Start does not spawn one
while a loop owns state/loop.lock. Tests use a temp state dir; nothing touches the real state/."""
import os

import pytest

import algolab.ops.state as st
from algolab.dashboard import control
from algolab.live import pipeline


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr(st, "STATE_DIR", tmp_path)
    monkeypatch.setattr(pipeline.automation, "is_enabled", lambda: True)
    monkeypatch.setattr(pipeline, "kill_switch_on", lambda: False)
    return tmp_path


def _hold_loop_lock(state_dir):
    """A live owner: this test process, with its real start token."""
    start = st._proc_start(os.getpid())
    (state_dir / "loop.lock").write_text(f"{os.getpid()} {start}" if start else str(os.getpid()))


def test_a_second_loop_exits_without_running(state, monkeypatch):
    _hold_loop_lock(state)
    called = []
    monkeypatch.setattr(pipeline, "run_loop", lambda *a, **k: called.append(1) or 0)
    assert pipeline.main(["--loop"]) == 0
    assert called == []


def test_the_first_loop_takes_the_lock_and_releases_it(state, monkeypatch):
    seen = {}

    def fake_loop(pause, sleep=None):
        seen["held"] = (state / "loop.lock").exists()
        return 0
    monkeypatch.setattr(pipeline, "run_loop", fake_loop)
    assert pipeline.main(["--loop"]) == 0
    assert seen["held"] is True
    assert not (state / "loop.lock").exists()


def test_dashboard_start_does_not_spawn_a_second_loop(state, monkeypatch):
    _hold_loop_lock(state)
    monkeypatch.setattr(control, "ROOT", state)
    monkeypatch.setattr(control, "start_algo", lambda: {"automation": True, "kill": False,
                                                        "trading_enabled": True})
    monkeypatch.setattr(control, "ensure_mt5", lambda: "running")
    popen_calls = []
    monkeypatch.setattr(control.subprocess, "Popen", lambda *a, **k: popen_calls.append(a) or None)
    out = control.start_cycle()
    assert out["started"] is False and "loop" in out["why"]
    assert popen_calls == []


def test_a_stale_loop_lock_does_not_block_start(state):
    (state / "loop.lock").write_text("999999999 123")       # no such process
    assert control.loop_running() is False
