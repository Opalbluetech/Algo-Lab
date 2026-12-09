"""Dashboard audit D2: Stop must not stop position management.

Stop still stops NEW entries (kill switch) and turns automation off. While any position may be open (tracked
positions, ladder groups, or a state file that cannot be read: fail closed), cycles keep running for management
with entries blocked. An automatic drawdown kill inside the Start loop does not end management either.
Everything runs in a temporary state folder; no broker call is made."""
import asyncio
import json
from types import SimpleNamespace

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
    return d


def _open_position(state):
    (state / "framework_positions.json").write_text(json.dumps({"123": {"symbol": "EURUSD", "side": "BUY"}}))


def _no_positions(state):
    (state / "framework_positions.json").write_text("{}")


def test_stop_with_an_open_position_still_runs_a_management_cycle(state, monkeypatch):
    automation.set_enabled(True, "test")
    _open_position(state)
    control.stop_algo()
    assert automation.is_enabled() is False and st.kill_switch_on()     # no new entries, loop stopped
    ran = []

    async def fake_cycle():
        ran.append(True)
        return {}

    monkeypatch.setattr(pipeline, "framework_cycle", fake_cycle)
    assert pipeline.main([]) == 0
    assert ran == [True]                                                # management still runs


def test_stop_with_no_open_position_runs_nothing(state, monkeypatch):
    automation.set_enabled(True, "test")
    _no_positions(state)
    control.stop_algo()

    def must_not_run():
        raise AssertionError("a cycle ran with automation off and nothing open")
    monkeypatch.setattr(pipeline, "framework_cycle", must_not_run)
    assert pipeline.main([]) == 0


def test_an_unreadable_positions_file_counts_as_open(state, monkeypatch):
    automation.set_enabled(False, "test")
    (state / "framework_positions.json").write_text("{not json")
    ran = []
    monkeypatch.setattr(pipeline, "run_once", lambda: ran.append(1) or 0)
    assert pipeline.main([]) == 0
    assert ran == [1]


def test_ladder_groups_count_as_open(state, monkeypatch):
    automation.set_enabled(False, "test")
    _no_positions(state)
    (state / "framework_groups.json").write_text(json.dumps({"g1": {"closed": False}}))
    ran = []
    monkeypatch.setattr(pipeline, "run_once", lambda: ran.append(1) or 0)
    assert pipeline.main([]) == 0
    assert ran == [1]


def test_loop_keeps_managing_after_an_automatic_drawdown_kill(state, monkeypatch):
    automation.set_enabled(True, "test")
    _open_position(state)
    runs = []

    def fake_once():
        runs.append(1)
        if len(runs) == 1:
            st.engage_kill("max drawdown breached")          # the automatic kill, inside the loop
        if len(runs) == 3:
            _no_positions(state)                              # management closes the last position
        return 0

    monkeypatch.setattr(pipeline, "run_once", fake_once)
    assert pipeline.run_loop(60, sleep=lambda s: None) == 0
    assert len(runs) == 3


def test_loop_ends_after_a_kill_once_nothing_is_open(state, monkeypatch):
    automation.set_enabled(True, "test")
    _no_positions(state)
    runs = []

    def fake_once():
        runs.append(1)
        st.engage_kill("max drawdown breached")
        return 0

    monkeypatch.setattr(pipeline, "run_once", fake_once)
    assert pipeline.run_loop(60, sleep=lambda s: None) == 0
    assert len(runs) == 1


def test_a_failed_cycle_with_open_positions_is_retried(state, monkeypatch):
    automation.set_enabled(True, "test")
    _open_position(state)
    runs = []

    def fake_once():
        runs.append(1)
        if len(runs) == 1:
            return 1                                          # MT5 did not answer
        _no_positions(state)
        st.engage_kill("test: nothing left to manage")
        return 0

    monkeypatch.setattr(pipeline, "run_once", fake_once)
    assert pipeline.run_loop(60, sleep=lambda s: None) == 0
    assert len(runs) == 2


def test_a_failed_cycle_without_positions_still_ends_the_loop(state, monkeypatch):
    automation.set_enabled(True, "test")
    _no_positions(state)
    runs = []
    monkeypatch.setattr(pipeline, "run_once", lambda: runs.append(1) or 1)
    assert pipeline.run_loop(60, sleep=lambda s: None) == 1
    assert len(runs) == 1


class _FakeAdapter:
    def __init__(self, equity=100000.0, open_positions=0):
        self.acct = SimpleNamespace(equity=equity, balance=equity, open_positions=open_positions, net_deposits=0.0)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def self_test(self):
        return [], []

    async def account(self):
        return self.acct


def _run_cycle(monkeypatch, automation_on):
    """Runs framework_cycle with a fake broker. Returns what run_framework was told about entries."""
    seen = {}

    async def fake_framework(ad, p, symbols, equity, **kw):
        seen["allow_entries"] = kw["allow_entries"]
        seen["reason"] = kw["entry_block_reason"]
        return None

    monkeypatch.setattr(pipeline, "check_interval", lambda cfg: None)
    monkeypatch.setattr(pipeline, "load_profile", lambda: {"dry_run": True})
    monkeypatch.setattr(pipeline, "Mt5Adapter", lambda: _FakeAdapter())
    monkeypatch.setattr(pipeline, "run_framework", fake_framework)
    monkeypatch.setattr(pipeline, "validation_gate", lambda: (True, "validated"))
    monkeypatch.setattr(pipeline, "append_equity", lambda e: None)
    monkeypatch.setattr(pipeline.alerts, "send", lambda *a, **k: None)
    automation.set_enabled(automation_on, "test")
    asyncio.run(pipeline.framework_cycle())
    return seen


def test_management_cycle_with_automation_off_blocks_entries(state, monkeypatch):
    _open_position(state)
    seen = _run_cycle(monkeypatch, automation_on=False)
    assert seen["allow_entries"] is False
    assert "automation" in seen["reason"]


def test_cycle_with_automation_on_and_valid_state_may_enter(state, monkeypatch):
    _no_positions(state)
    seen = _run_cycle(monkeypatch, automation_on=True)
    assert seen["allow_entries"] is True


def test_the_scheduled_task_flag_is_accepted(state, monkeypatch):
    """install_windows.ps1 registers `-m algolab.live.pipeline --framework`. Before this flag was accepted, every
    scheduled run exited with an argument error, so no cycle managed open positions."""
    automation.set_enabled(True, "test")
    ran = []
    monkeypatch.setattr(pipeline, "run_once", lambda: ran.append(1) or 0)
    assert pipeline.main(["--framework"]) == 0
    assert ran == [1]
