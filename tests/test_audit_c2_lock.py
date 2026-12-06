"""Audit C2: a cycle lock is taken over only when its owner process is gone (never by age alone);
every MT5 call has a timeout."""
import asyncio
import os
import subprocess
import sys
import time

import pytest

from algolab.live import adapter as A
from algolab.ops import state as S


@pytest.fixture
def state_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "STATE_DIR", tmp_path)
    return tmp_path


def _dead_pid():
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


def _age(path, minutes):
    t = time.time() - minutes * 60
    os.utime(path, (t, t))


def test_a_lock_held_by_a_live_process_is_never_stolen_however_old(state_dir):
    lock = state_dir / "framework.lock"
    lock.write_text(str(os.getpid()))            # this test process is alive
    _age(lock, 24 * 60)                          # a day old: age must not matter
    with pytest.raises(S.LockBusy):
        with S.cycle_lock("framework"):
            pass
    assert lock.exists()


def test_a_lock_left_by_a_dead_process_is_taken_over(state_dir):
    lock = state_dir / "framework.lock"
    lock.write_text(str(_dead_pid()))
    with S.cycle_lock("framework"):
        assert lock.read_text().split()[0] == str(os.getpid())
    assert not lock.exists()


def test_an_unreadable_lock_fails_closed(state_dir):
    lock = state_dir / "framework.lock"
    lock.write_text("")                          # e.g. a crash between create and write
    _age(lock, 24 * 60)
    with pytest.raises(S.LockBusy, match="unreadable"):
        with S.cycle_lock("framework"):
            pass
    assert lock.exists()


def test_the_lock_is_released_after_the_cycle(state_dir):
    with S.cycle_lock("framework"):
        pass
    assert not (state_dir / "framework.lock").exists()


def test_an_mt5_call_that_hangs_fails_with_an_adapter_error(monkeypatch):
    monkeypatch.setattr(A, "_limits", lambda: {"max_tick_age_s": 5, "max_server_offset_s": 0,
                                               "mt5_call_timeout_s": 0.05})
    ad = A.Mt5Adapter()

    def hang():
        time.sleep(1.0)

    with pytest.raises(A.AdapterError, match="timed out"):
        asyncio.run(ad._run(hang))


def test_a_live_pid_now_owned_by_another_process_is_taken_over(state_dir, monkeypatch):
    """PID reuse after a crash: the PID is alive, but its start time is not the one the lock recorded."""
    lock = state_dir / "framework.lock"
    lock.write_text(f"{os.getpid()} 1")                 # the recorded start time belongs to a dead process
    monkeypatch.setattr(S, "_proc_start", lambda pid: "2")
    with S.cycle_lock("framework"):
        assert lock.read_text().split()[0] == str(os.getpid())
    assert not lock.exists()


def test_a_live_pid_with_the_recorded_start_time_is_busy(state_dir, monkeypatch):
    lock = state_dir / "framework.lock"
    lock.write_text(f"{os.getpid()} 42")
    monkeypatch.setattr(S, "_proc_start", lambda pid: "42")
    with pytest.raises(S.LockBusy, match="already running"):
        with S.cycle_lock("framework"):
            pass
    assert lock.exists()


def test_an_unreadable_start_time_keeps_a_live_lock_held(state_dir, monkeypatch):
    """Fail closed: when the OS will not say who the PID is now, the lock is not stolen."""
    lock = state_dir / "framework.lock"
    lock.write_text(f"{os.getpid()} 42")
    monkeypatch.setattr(S, "_proc_start", lambda pid: None)
    with pytest.raises(S.LockBusy, match="already running"):
        with S.cycle_lock("framework"):
            pass
    assert lock.exists()


def test_a_lock_without_a_start_time_still_counts_as_held_when_the_pid_is_alive(state_dir):
    lock = state_dir / "framework.lock"
    lock.write_text(str(os.getpid()))                   # written by an older version
    with pytest.raises(S.LockBusy):
        with S.cycle_lock("framework"):
            pass
    assert lock.exists()


def test_the_lock_records_the_start_time_of_the_owner(state_dir):
    with S.cycle_lock("framework"):
        parts = (state_dir / "framework.lock").read_text().split()
        assert parts[0] == str(os.getpid())
        assert len(parts) == 2 and parts[1] == S._proc_start(os.getpid())
