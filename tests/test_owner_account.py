"""Owner account: sign-up, password, one-time recovery codes, optional TOTP 2FA. All state goes to a temp folder."""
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


def test_create_returns_ten_codes_and_stores_only_hashes(state_dir):
    codes = owner.create("alice", PW)
    assert len(codes) == owner.RECOVERY_COUNT
    raw = (state_dir / "owner.json").read_text()
    assert PW not in raw
    for c in codes:
        assert c not in raw
    assert owner.status()["recovery_left"] == 10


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


def test_recovery_code_resets_password_and_is_single_use():
    codes = owner.create("alice", PW)
    assert owner.reset_with_recovery_code(codes[0].lower(), "brand new password 1")
    assert owner.verify_password("alice", "brand new password 1")
    assert not owner.verify_password("alice", PW)
    # the same code cannot be used again
    assert not owner.reset_with_recovery_code(codes[0], "another password 22")
    assert owner.status()["recovery_left"] == 9


def test_wrong_recovery_code_changes_nothing():
    owner.create("alice", PW)
    assert not owner.reset_with_recovery_code("NOPE-NOPE", "brand new password 1")
    assert owner.verify_password("alice", PW)


def test_change_password_needs_current():
    owner.create("alice", PW)
    with pytest.raises(owner.OwnerError):
        owner.change_password("wrong wrong wrong", "brand new password 1")
    owner.change_password(PW, "brand new password 1")
    assert owner.verify_password("alice", "brand new password 1")


def test_regenerate_codes_replaces_old_ones():
    old = owner.create("alice", PW)
    new = owner.regenerate_recovery_codes(PW)
    assert set(new).isdisjoint(old)
    assert not owner.reset_with_recovery_code(old[0], "brand new password 1")
    assert owner.reset_with_recovery_code(new[0], "brand new password 1")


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
    assert owner.status() == {"exists": False, "totp_enabled": False, "recovery_left": 0}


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
