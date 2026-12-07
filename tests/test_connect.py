"""The Sign in check. The browser and MT5 are never started: the child process is replaced by a fake."""
import json
import subprocess

import pytest

from algolab.live import connect


@pytest.fixture(autouse=True)
def no_real_mt5(monkeypatch):
    from algolab.dashboard import control
    monkeypatch.setattr(control, "ensure_mt5", lambda: "started")


def test_scrub_removes_every_secret_value(monkeypatch):
    monkeypatch.setenv("MT5_PASSWORD", "hunter2-secret")
    monkeypatch.setenv("FF_PASSWORD", "ff-secret-pass")
    monkeypatch.setenv("FF_LOGIN", "trader42")
    text = connect.scrub("failed for trader42 with hunter2-secret and ff-secret-pass")
    assert "hunter2-secret" not in text and "ff-secret-pass" not in text and "trader42" not in text


def test_child_answer_is_read_from_the_last_json_line(monkeypatch):
    fake = subprocess.CompletedProcess(args=[], returncode=0,
                                       stdout="some noise\n" + json.dumps({"ok": True, "login": 1}) + "\n", stderr="")
    monkeypatch.setattr(connect.subprocess, "run", lambda *a, **k: fake)
    assert connect._child(["x"], 5) == {"ok": True, "login": 1}


def test_child_without_an_answer_is_reported_not_raised(monkeypatch):
    fake = subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="Traceback...\nModuleNotFoundError")
    monkeypatch.setattr(connect.subprocess, "run", lambda *a, **k: fake)
    result = connect._child(["x"], 5)
    assert result["ok"] is False and "ModuleNotFoundError" in result["error"]


def test_timeout_is_reported(monkeypatch):
    def boom(*a, **k):
        raise subprocess.TimeoutExpired(cmd="x", timeout=5)
    monkeypatch.setattr(connect.subprocess, "run", boom)
    assert connect._child(["x"], 5)["ok"] is False


def test_run_checks_records_both_results_and_writes_no_secret(monkeypatch, isolated_state, owner_account):
    monkeypatch.setenv("MT5_PASSWORD", "hunter2-secret")
    monkeypatch.setenv("FF_PASSWORD", "ff-secret-pass")
    answers = [{"ok": True, "login": 7, "server": "Demo"}, {"ok": False, "error": "refused"}]
    monkeypatch.setattr(connect, "_child", lambda cmd, timeout: answers.pop(0))
    result = connect.run_checks()
    assert result["mt5"]["ok"] is True and result["forex_factory"]["ok"] is False
    saved = (isolated_state / "connect.json").read_text()
    assert "hunter2-secret" not in saved and "ff-secret-pass" not in saved
    assert connect.last_result()["mt5"]["login"] == 7


def test_only_one_check_at_a_time(monkeypatch, owner_account):
    monkeypatch.setattr(connect, "_child", lambda cmd, timeout: {"ok": True})
    connect._run_lock.acquire()
    try:
        with pytest.raises(connect.ConnectError):
            connect.run_checks()
    finally:
        connect._run_lock.release()


def test_forex_factory_refuses_to_run_without_a_login(monkeypatch):
    monkeypatch.delenv("FF_LOGIN", raising=False)
    monkeypatch.delenv("FF_PASSWORD", raising=False)
    pytest.importorskip("playwright")
    assert connect._ff_check()["ok"] is False


def test_config_selectors_are_present():
    cfg = connect._config()
    for key in ("login_url", "user_selector", "password_selector", "submit_selector"):
        assert cfg["forex_factory"][key]
    assert cfg["timeout_seconds"] > 0


def test_api_connect_routes(owner_account, monkeypatch, tmp_path):
    pytest.importorskip("httpx")
    import base64
    from fastapi.testclient import TestClient
    from algolab.dashboard import api
    monkeypatch.setattr(connect, "_child", lambda cmd, timeout: {"ok": True})
    client = TestClient(api.app)
    client.headers.update({"Authorization": "Basic " + base64.b64encode(f"owner:{owner_account}".encode()).decode()})
    assert client.get("/api/connect").json()["result"] is None
    body = client.post("/api/connect").json()
    assert body["result"]["mt5"]["ok"] is True
    assert client.get("/api/connect").json()["result"]["forex_factory"]["ok"] is True
