"""Owner account: sign-up, password, optional TOTP 2FA and the 2FA-based password reset. All state goes to a temp folder."""
import json

import pyotp
import pytest

from algolab.dashboard import owner
from algolab.ops import state as st


@pytest.fixture(autouse=True)
def state_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(st, "STATE_DIR", tmp_path)
    from cryptography.fernet import Fernet
    key = tmp_path / "key"
    key.write_bytes(Fernet.generate_key())
    key.chmod(0o600)
    monkeypatch.setattr(owner.S, "_key_path", lambda: key)
    return tmp_path


PW = "correct horse battery"


def test_create_stores_only_a_hash_and_no_recovery_codes(state_dir):
    assert owner.create("alice", PW) is None
    raw = (state_dir / "owner.json").read_text()
    assert PW not in raw
    assert "recovery" not in json.loads(raw)
    assert "recovery_left" not in owner.status()


def test_create_twice_refused():
    owner.create("alice", PW)
    with pytest.raises(owner.OwnerError):
        owner.create("bob", PW)


def test_short_password_refused():
    with pytest.raises(owner.OwnerError):
        owner.create("alice", "short")


def test_verify_password_right_and_wrong():
    owner.create("alice", PW)
    assert owner.verify_password("alice", PW)
    assert not owner.verify_password("alice", PW + "x")
    assert not owner.verify_password("mallory", PW)


def test_verify_password_without_account_is_false():
    assert not owner.verify_password("alice", PW)


def _enable_2fa(password: str = PW) -> str:
    """Creates the owner account with 2FA on. Returns the TOTP secret."""
    owner.create("alice", password)
    setup = owner.totp_setup(password)
    owner.totp_confirm(pyotp.TOTP(setup["secret"]).now())
    return setup["secret"]


def test_2fa_code_resets_password():
    secret = _enable_2fa()
    assert owner.reset_password_with_totp(pyotp.TOTP(secret).now(), "brand new password 1")
    assert owner.verify_password("alice", "brand new password 1")
    assert not owner.verify_password("alice", PW)


def test_wrong_2fa_code_changes_nothing_on_reset():
    _enable_2fa()
    assert not owner.reset_password_with_totp("000000", "brand new password 1")
    assert owner.verify_password("alice", PW)


def test_reset_refused_when_2fa_is_off():
    owner.create("alice", PW)
    with pytest.raises(owner.TwoFactorRequired, match="Turn on 2FA first"):
        owner.reset_password_with_totp("000000", "brand new password 1")
    assert owner.verify_password("alice", PW)


def test_reset_refuses_a_weak_password_before_checking_the_code():
    secret = _enable_2fa()
    with pytest.raises(owner.OwnerError):
        owner.reset_password_with_totp(pyotp.TOTP(secret).now(), "short")
    assert owner.verify_password("alice", PW)


def test_change_password_needs_current():
    owner.create("alice", PW)
    with pytest.raises(owner.OwnerError):
        owner.change_password("wrong wrong wrong", "brand new password 1")
    owner.change_password(PW, "brand new password 1")
    assert owner.verify_password("alice", "brand new password 1")


def test_change_password_with_2fa_needs_a_valid_code():
    secret = _enable_2fa()
    with pytest.raises(owner.TwoFactorError):
        owner.change_password(PW, "brand new password 1")
    with pytest.raises(owner.TwoFactorError):
        owner.change_password(PW, "brand new password 1", code="000000")
    assert owner.verify_password("alice", PW)
    owner.change_password(PW, "brand new password 1", code=pyotp.TOTP(secret).now())
    assert owner.verify_password("alice", "brand new password 1")


def test_change_password_with_2fa_still_needs_the_current_password():
    secret = _enable_2fa()
    with pytest.raises(owner.OwnerError) as err:
        owner.change_password("wrong wrong wrong", "brand new password 1", code=pyotp.TOTP(secret).now())
    assert not isinstance(err.value, owner.TwoFactorError)
    assert owner.verify_password("alice", PW)


def test_totp_setup_confirm_and_check(state_dir):
    owner.create("alice", PW)
    setup = owner.totp_setup(PW)
    assert setup["qr_svg"].lstrip().startswith("<?xml") or "<svg" in setup["qr_svg"]
    assert "otpauth://totp/" in setup["uri"]
    assert not owner.totp_enabled()
    assert owner.check_totp("000000") is True  # 2FA off: no code needed

    with pytest.raises(owner.OwnerError):
        owner.totp_confirm("000000")
    owner.totp_confirm(pyotp.TOTP(setup["secret"]).now())
    assert owner.totp_enabled()

    # secret is stored encrypted, not in plain text
    assert setup["secret"] not in (state_dir / "owner.json").read_text()
    assert not owner.check_totp("000000")
    assert owner.check_totp(pyotp.TOTP(setup["secret"]).now())


def test_totp_disable_needs_password_and_code():
    owner.create("alice", PW)
    setup = owner.totp_setup(PW)
    owner.totp_confirm(pyotp.TOTP(setup["secret"]).now())
    with pytest.raises(owner.OwnerError):
        owner.totp_disable("wrong wrong wrong", pyotp.TOTP(setup["secret"]).now())
    with pytest.raises(owner.OwnerError):
        owner.totp_disable(PW, "000000")
    owner.totp_disable(PW, pyotp.TOTP(setup["secret"]).now())
    assert not owner.totp_enabled()


def test_totp_setup_needs_correct_password():
    owner.create("alice", PW)
    with pytest.raises(owner.OwnerError):
        owner.totp_setup("wrong wrong wrong")


def test_status_without_account():
    assert owner.status() == {"exists": False, "totp_enabled": False}


def test_unreadable_file_fails_closed(state_dir):
    (state_dir / "owner.json").write_text("{not json")
    assert not owner.verify_password("alice", PW)
    assert owner.status()["unreadable"] is True
    with pytest.raises(owner.OwnerError):
        owner.create("alice", PW)


def test_reset_on_this_machine_needs_no_old_password():
    owner.create("alice", PW)
    owner.set_password_on_this_machine("machine set 1234")
    assert owner.verify_password("alice", "machine set 1234")
    with pytest.raises(owner.OwnerError):
        owner.set_password_on_this_machine("short")
    assert owner.verify_password("alice", "machine set 1234")
