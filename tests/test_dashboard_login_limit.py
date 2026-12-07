"""Wrong-password lockout for the dashboard. Uses a fake clock so no test waits."""
import base64
import json

import pytest

from algolab.dashboard import security as sec


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def _hdr(password: str) -> str:
    return "Basic " + base64.b64encode(f"owner:{password}".encode()).decode()


@pytest.fixture
def env(owner_account):
    assert owner_account == "correct-horse"
    clock = Clock()
    lim = sec.LoginLimiter(max_failures=3, window_seconds=60, lockout_seconds=600, clock=clock)
    return lim, clock


def test_correct_password_is_accepted(env):
    lim, _ = env
    assert sec.authenticate(_hdr("correct-horse"), limiter=lim) == (True, 0.0)


def test_three_wrong_passwords_lock_every_login_for_the_lockout_period(env):
    lim, clock = env
    for _ in range(3):
        assert sec.authenticate(_hdr("guess"), limiter=lim) == (False, 0.0)
    ok, wait = sec.authenticate(_hdr("correct-horse"), limiter=lim)
    assert not ok and wait == pytest.approx(600)              # even the right password is refused now
    clock.t += 599
    assert sec.authenticate(_hdr("correct-horse"), limiter=lim)[0] is False
    clock.t += 2
    assert sec.authenticate(_hdr("correct-horse"), limiter=lim) == (True, 0.0)


def test_failures_outside_the_window_do_not_add_up(env):
    lim, clock = env
    sec.authenticate(_hdr("guess"), limiter=lim)
    sec.authenticate(_hdr("guess"), limiter=lim)
    clock.t += 61                                              # both fall out of the 60 s window
    sec.authenticate(_hdr("guess"), limiter=lim)
    assert lim.locked_for() == 0.0


def test_a_correct_login_clears_the_count(env):
    lim, _ = env
    sec.authenticate(_hdr("guess"), limiter=lim)
    sec.authenticate(_hdr("guess"), limiter=lim)
    assert sec.authenticate(_hdr("correct-horse"), limiter=lim)[0] is True
    sec.authenticate(_hdr("guess"), limiter=lim)
    sec.authenticate(_hdr("guess"), limiter=lim)
    assert lim.locked_for() == 0.0                             # 2 failures after a reset: not locked yet


def test_a_request_without_credentials_is_not_a_failure(env):
    """A browser's first request carries no password: it gets the 401 challenge, and that is all."""
    lim, _ = env
    for _ in range(10):
        assert sec.authenticate(None, limiter=lim) == (False, 0.0)
    assert lim.locked_for() == 0.0


def test_limits_come_from_config_and_must_be_positive(env, tmp_path, monkeypatch):
    cfg = tmp_path / "dashboard.json"
    cfg.write_text(json.dumps({"max_failed_logins": 4, "failure_window_seconds": 120, "lockout_seconds": 300}))
    monkeypatch.setattr(sec, "LIMITS_FILE", cfg)
    monkeypatch.setattr(sec, "_limiter", None)
    lim = sec.login_limiter()
    assert (lim.max_failures, lim.window, lim.lockout) == (4, 120.0, 300.0)
    monkeypatch.setattr(sec, "_limiter", None)
    with pytest.raises(ValueError):
        sec.LoginLimiter(0, 60, 600)


def test_the_api_returns_429_with_retry_after_during_lockout(env, monkeypatch):
    """Wiring check through the real middleware: 3 wrong passwords, then the right one is refused with 429."""
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient
    from algolab.dashboard import api

    lim, _ = env
    monkeypatch.setattr(sec, "_limiter", lim)
    client = TestClient(api.app)
    for _ in range(3):
        assert client.get("/api/status", headers={"Authorization": _hdr("guess")}).status_code == 401
    r = client.get("/api/status", headers={"Authorization": _hdr("correct-horse")})
    assert r.status_code == 429
    assert int(r.headers["Retry-After"]) >= 600
