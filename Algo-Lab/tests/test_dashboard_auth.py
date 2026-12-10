"""HTTP sign-in for the dashboard: owner sign-up, login, sessions, 2FA-based password reset, account routes and 2FA."""
import pyotp
import pytest

from algolab.dashboard import owner, security

pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402

from algolab.dashboard import api  # noqa: E402


@pytest.fixture
def client(tmp_path, monkeypatch):
    from cryptography.fernet import Fernet
    from algolab.ops import state as st
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    key = tmp_path / "key"
    key.write_bytes(Fernet.generate_key())
    key.chmod(0o600)
    monkeypatch.setattr(st, "STATE_DIR", state_dir)
    monkeypatch.setattr(owner.S, "_key_path", lambda: key)
    monkeypatch.setattr(api, "ROOT", tmp_path)
    return TestClient(api.app)


PW = "correct-horse"


def _signup(client):
    res = client.post("/api/auth/signup", json={"username": "owner", "password": PW})
    assert res.status_code == 200, res.text
    return res.json()


def _enable_2fa(client):
    """Turns 2FA on over HTTP. Returns the TOTP secret."""
    setup = client.post("/api/account/totp/setup", json={"password": PW}).json()
    assert client.post("/api/account/totp/confirm", json={"code": pyotp.TOTP(setup["secret"]).now()}).status_code == 200
    return setup["secret"]


def test_before_signup_pages_go_to_signup_and_api_is_503(client):
    assert client.get("/api/status").status_code == 503
    page = client.get("/", follow_redirects=False)
    assert page.status_code == 303 and page.headers["location"] == "/signup"
    assert client.get("/signup").status_code == 200
    assert client.get("/api/auth/state").json()["exists"] is False


def test_signup_signs_in_and_returns_no_recovery_codes(client):
    assert "recovery_codes" not in _signup(client)
    assert "algolab_session" in client.cookies
    assert client.get("/api/status").status_code != 401
    assert client.post("/api/auth/signup", json={"username": "x", "password": PW}).status_code == 400


def test_signup_refuses_a_short_password(client):
    res = client.post("/api/auth/signup", json={"username": "owner", "password": "short"})
    assert res.status_code == 400


def test_login_logout_cycle(client):
    _signup(client)
    client.post("/api/auth/logout")
    assert client.get("/api/status").status_code == 401
    assert client.post("/api/auth/login", json={"username": "owner", "password": "wrong-wrong-wrong"}).status_code == 401
    assert client.post("/api/auth/login", json={"username": "owner", "password": PW}).status_code == 200
    assert client.get("/api/status").status_code != 401


def test_repeated_wrong_logins_lock_out(client):
    _signup(client)
    client.post("/api/auth/logout")
    for _ in range(security.login_limiter().max_failures):
        client.post("/api/auth/login", json={"username": "owner", "password": "nope-nope-nope"})
    res = client.post("/api/auth/login", json={"username": "owner", "password": PW})
    assert res.status_code == 429 and "Retry-After" in res.headers


def test_forgot_password_refused_when_2fa_is_off(client):
    _signup(client)
    client.post("/api/auth/logout")
    res = client.post("/api/auth/recover", json={"code": "123456", "new_password": "brand new password 2"})
    assert res.status_code == 409
    assert res.json()["detail"] == "Turn on 2FA first: forgot password needs a 2FA code"
    assert client.post("/api/auth/login", json={"username": "owner", "password": PW}).status_code == 200


def test_2fa_code_sets_new_password_and_signs_everyone_out(client):
    _signup(client)
    secret = _enable_2fa(client)
    client.post("/api/auth/logout")
    res = client.post("/api/auth/recover", json={"code": pyotp.TOTP(secret).now(), "new_password": "brand new password 2"})
    assert res.status_code == 200
    assert client.get("/api/status").status_code == 401
    # the old password is gone; the new one still needs the 2FA code
    assert client.post("/api/auth/login", json={"username": "owner", "password": PW, "code": pyotp.TOTP(secret).now()}).status_code == 401
    assert client.post("/api/auth/login", json={"username": "owner", "password": "brand new password 2",
                                                "code": pyotp.TOTP(secret).now()}).status_code == 200


def test_wrong_2fa_code_on_reset_is_401_and_changes_nothing(client):
    _signup(client)
    _enable_2fa(client)
    client.post("/api/auth/logout")
    res = client.post("/api/auth/recover", json={"code": "000000", "new_password": "brand new password 2"})
    assert res.status_code == 401
    assert client.post("/api/auth/login", json={"username": "owner", "password": PW, "code": "x"}).status_code == 401


def test_repeated_wrong_2fa_codes_on_reset_lock_out(client):
    _signup(client)
    secret = _enable_2fa(client)
    client.post("/api/auth/logout")
    for _ in range(security.login_limiter().max_failures):
        client.post("/api/auth/recover", json={"code": "000000", "new_password": "brand new password 2"})
    res = client.post("/api/auth/recover", json={"code": pyotp.TOTP(secret).now(), "new_password": "brand new password 2"})
    assert res.status_code == 429 and "Retry-After" in res.headers


def test_weak_password_on_reset_is_refused_and_changes_nothing(client):
    _signup(client)
    secret = _enable_2fa(client)
    client.post("/api/auth/logout")
    res = client.post("/api/auth/recover", json={"code": pyotp.TOTP(secret).now(), "new_password": "short"})
    assert res.status_code == 400
    assert client.post("/api/auth/login", json={"username": "owner", "password": PW, "code": pyotp.TOTP(secret).now()}).status_code == 200


def test_account_routes_need_a_session(client):
    _signup(client)
    client.post("/api/auth/logout")
    res = client.post("/api/account/password", json={"old_password": PW, "new_password": "brand new password 4"})
    assert res.status_code == 401
    assert client.post("/api/account/totp/setup", json={"password": PW}).status_code == 401


def test_password_change_keeps_this_browser_signed_in(client):
    _signup(client)
    res = client.post("/api/account/password", json={"old_password": PW, "new_password": "brand new password 4"})
    assert res.status_code == 200
    assert client.get("/api/status").status_code != 401


def test_password_change_with_2fa_needs_a_valid_code(client):
    _signup(client)
    secret = _enable_2fa(client)
    body = {"old_password": PW, "new_password": "brand new password 4"}
    assert client.post("/api/account/password", json=body).status_code == 401
    assert client.post("/api/account/password", json={**body, "code": "000000"}).status_code == 401
    assert client.post("/api/account/password", json={**body, "old_password": "wrong-wrong-wrong",
                                                      "code": pyotp.TOTP(secret).now()}).status_code == 400
    res = client.post("/api/account/password", json={**body, "code": pyotp.TOTP(secret).now()})
    assert res.status_code == 200
    assert client.get("/api/status").status_code != 401


def test_2fa_setup_confirm_then_login_needs_the_code(client):
    _signup(client)
    setup = client.post("/api/account/totp/setup", json={"password": PW}).json()
    assert "<svg" in setup["qr_svg"] and "otpauth://" in setup["uri"]
    client.post("/api/account/totp/confirm", json={"code": pyotp.TOTP(setup["secret"]).now()})
    client.post("/api/auth/logout")
    assert client.post("/api/auth/login", json={"username": "owner", "password": PW}).status_code == 401
    code = pyotp.TOTP(setup["secret"]).now()
    assert client.post("/api/auth/login", json={"username": "owner", "password": PW, "code": code}).status_code == 200


def test_auth_state_reports_2fa_and_session(client):
    _signup(client)
    state = client.get("/api/auth/state").json()
    assert state["exists"] is True and state["signed_in"] is True and state["totp_enabled"] is False
    assert "recovery_left" not in state
