"""Dashboard cycle control: start (clear kill switch, run one cycle now), stop, reset, and plain settings.
Everything runs in a temporary state folder; no process is launched (subprocess.Popen is faked)."""
import base64
import os

import pytest

from algolab.dashboard import control, settings
from algolab.ops import state as st


@pytest.fixture
def env(tmp_path, monkeypatch, owner_account):
    state = tmp_path / "state"
    state.mkdir(exist_ok=True)
    monkeypatch.setattr(st, "STATE_DIR", state)
    monkeypatch.setattr(control, "ROOT", tmp_path)
    monkeypatch.delenv("DASH_ALLOW_WRITES", raising=False)
    launched = []

    class FakeProc:
        pid = 4242

    def fake_popen(cmd, **kw):
        launched.append(cmd)
        return FakeProc()

    monkeypatch.setattr(control.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(control, "ensure_mt5", lambda: "running")   # no real terminal in tests
    return state, tmp_path, launched


def _hold_lock(state, pid=None):
    """A framework lock owned by a live process (this test process) unless another pid is given."""
    pid = pid or os.getpid()
    start = st._proc_start(pid)
    (state / "framework.lock").write_text(f"{pid} {start}" if start else str(pid))


def test_start_clears_the_kill_switch_and_runs_one_cycle(env):
    state, root, launched = env
    st.engage_kill("test")
    out = control.start_cycle()
    assert out["started"] is True and out["kill"] is False
    assert not st.kill_switch_on()
    assert len(launched) == 1 and "algolab.live.pipeline" in launched[0]


def test_start_does_not_start_a_second_cycle_while_one_runs(env):
    state, root, launched = env
    _hold_lock(state)
    out = control.start_cycle()
    assert out["started"] is False and "already running" in out["why"]
    assert launched == []


def test_an_unreadable_lock_counts_as_running_and_blocks_reset(env):
    state, root, launched = env
    (state / "framework.lock").write_text("")
    assert control.cycle_running() is True
    with pytest.raises(control.CycleError):
        control.reset_cycle()


def test_reset_archives_the_last_cycle_reports_and_removes_a_dead_lock(env):
    state, root, launched = env
    (state / "framework_last_cycle.json").write_text('{"ts": "old"}')
    (state / "live_last_cycle.json").write_text('{"ts": "old"}')
    (state / "framework.lock").write_text("999999999")           # no such process
    (state / "journal.jsonl").write_text('{"kind": "open"}\n')
    out = control.reset_cycle()
    assert sorted(out["archived"]) == ["framework_last_cycle.json", "live_last_cycle.json"]
    assert out["stale_lock_removed"] is True
    assert not (state / "framework_last_cycle.json").exists()
    assert (state / "archive").is_dir()
    assert (state / "journal.jsonl").read_text() == '{"kind": "open"}\n'   # the journal is never touched


def test_reset_keeps_the_kill_switch_as_it_was(env):
    state, root, launched = env
    st.engage_kill("test")
    control.reset_cycle()
    assert st.kill_switch_on()


def test_reset_is_refused_while_a_cycle_runs_and_archives_nothing(env):
    state, root, launched = env
    _hold_lock(state)
    (state / "framework_last_cycle.json").write_text('{"ts": "now"}')
    with pytest.raises(control.CycleError):
        control.reset_cycle()
    assert (state / "framework_last_cycle.json").exists()


# ---- HTTP: the write gate and the stop path

@pytest.fixture
def client(env, monkeypatch):
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient
    from algolab.dashboard import api
    return TestClient(api.app)


def _auth():
    return {"Authorization": "Basic " + base64.b64encode(b"owner:correct-horse").decode()}


def test_start_and_reset_are_refused_when_writes_are_disabled(client, env):
    assert client.post("/api/cycle/start", headers=_auth()).status_code == 403
    assert client.post("/api/cycle/reset", headers=_auth()).status_code == 403


def test_stop_is_always_allowed(client, env):
    r = client.post("/api/cycle/stop", headers=_auth())
    assert r.status_code == 200 and r.json()["kill"] is True


def test_start_through_the_api_when_writes_are_enabled(client, env, monkeypatch):
    monkeypatch.setenv("DASH_ALLOW_WRITES", "true")
    state, root, launched = env
    r = client.post("/api/cycle/start", headers=_auth())
    assert r.status_code == 200 and r.json()["started"] is True
    assert len(launched) == 1


def test_status_reports_whether_writes_are_enabled(client, env, monkeypatch):
    body = client.get("/api/cycle", headers=_auth()).json()
    assert body["writes_enabled"] is False and "cycle_running" in body


# ---- plain settings

def test_plain_settings_need_writes_and_an_allowed_key(tmp_path):
    with pytest.raises(settings.SettingsError):
        settings.save_plain("MT5_LOGIN", "12345", root=tmp_path, allow_writes=False)
    with pytest.raises(settings.SettingsError):
        settings.save_plain("PATH", "/bin", root=tmp_path, allow_writes=True)


def test_plain_settings_refuse_a_line_break(tmp_path, monkeypatch):
    monkeypatch.setattr(st, "STATE_DIR", tmp_path / "state")
    with pytest.raises(settings.SettingsError):
        settings.save_plain("MT5_SERVER", "broker\nDRY_RUN=false", root=tmp_path, allow_writes=True)
    assert not (tmp_path / ".env").exists() or "DRY_RUN=false" not in (tmp_path / ".env").read_text()


def test_plain_setting_is_saved_to_env_and_audited_in_the_test_state(tmp_path, monkeypatch):
    state = tmp_path / "state"
    monkeypatch.setattr(st, "STATE_DIR", state)
    (tmp_path / ".env").write_text("DRY_RUN=true\n")          # save_plain edits an existing .env, never creates one
    settings.save_plain("MT5_LOGIN", "12345", root=tmp_path, allow_writes=True)
    from algolab.ops import secrets as S
    assert S._parse(tmp_path / ".env")["MT5_LOGIN"] == "12345"
    assert (state / "settings_changes.jsonl").exists()


def test_reset_kill_clears_only_the_kill_switch(env):
    state, root, launched = env
    st.engage_kill("test")
    out = control.reset_kill()
    assert out["kill"] is False and not st.kill_switch_on()
    assert launched == []          # no cycle is started by a kill reset
