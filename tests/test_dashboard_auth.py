"""HTTP sign-in for the dashboard: owner sign-up, login, sessions, recovery, account routes and 2FA."""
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
    return res.json()["recovery_codes"]


def test_before_signup_pages_go_to_signup_and_api_is_503(client):
    assert client.get("/api/status").status_code == 503
    page = client.get("/", follow_redirects=False)
    assert page.status_code == 303 and page.headers["location"] == "/signup"
    assert client.get("/signup").status_code == 200
    assert client.get("/api/auth/state").json()["exists"] is False


def test_signup_gives_ten_codes_and_signs_in(client):
    codes = _signup(client)
    assert len(codes) == 10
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


def test_recovery_code_sets_new_password_and_signs_everyone_out(client):
    codes = _signup(client)
    client.post("/api/auth/logout")
    res = client.post("/api/auth/recover", json={"recovery_code": codes[0], "new_password": "brand new password 2"})
    assert res.status_code == 200
    assert client.get("/api/status").status_code == 401
    assert client.post("/api/auth/login", json={"username": "owner", "password": "brand new password 2"}).status_code == 200
    # the same code cannot be used twice
    client.post("/api/auth/logout")
    again = client.post("/api/auth/recover", json={"recovery_code": codes[0], "new_password": "another password 3"})
    assert again.status_code == 401


def test_account_routes_need_a_session(client):
    _signup(client)
    client.post("/api/auth/logout")
    res = client.post("/api/account/recovery-codes", json={"password": PW})
    assert res.status_code == 401


def test_password_change_keeps_this_browser_signed_in(client):
    _signup(client)
    res = client.post("/api/account/password", json={"old_password": PW, "new_password": "brand new password 4"})
    assert res.status_code == 200
    assert client.get("/api/status").status_code != 401


def test_recovery_codes_can_be_regenerated_with_the_password(client):
    _signup(client)
    res = client.post("/api/account/recovery-codes", json={"password": PW})
    assert res.status_code == 200 and len(res.json()["recovery_codes"]) == 10
    assert client.post("/api/account/recovery-codes", json={"password": "wrong-wrong-wrong"}).status_code == 400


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
    assert state["recovery_left"] == 10
