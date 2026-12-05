"""Encrypted secrets store: Fernet values in .env, a key file outside the repo, atomic .env writes.

Every test uses a temp folder. The sentinel below must never appear in logs, exception text or a plain .env."""
import logging
import os
import stat
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from algolab.ops import secrets as S

SENTINEL = "SENTINEL-p4ss-7731-do-not-leak"
REPO = Path(__file__).resolve().parents[1]


@pytest.fixture
def keyfile(tmp_path, monkeypatch):
    key = tmp_path / "keys" / "algolab.key"
    key.parent.mkdir()
    key.write_bytes(Fernet.generate_key())
    os.chmod(key, 0o600)
    monkeypatch.setenv("ALGOLAB_KEY_FILE", str(key))
    return key


@pytest.fixture
def env_file(tmp_path):
    path = tmp_path / ".env"
    path.write_text("MT5_LOGIN=12345\nMT5_SERVER=Demo-Server\nMT5_PASSWORD=plain-old\n", encoding="utf-8")
    return path


# ---- encryption primitives ----

def test_round_trip(keyfile):
    token = S.encrypt(SENTINEL)
    assert token.startswith("ENC:")
    assert SENTINEL not in token
    assert S.decrypt(token) == SENTINEL


def test_mask_shows_only_the_last_four():
    assert S.mask(SENTINEL) == "****" + SENTINEL[-4:]
    assert S.mask("ab") == "****"


def test_empty_values_are_refused(keyfile):
    with pytest.raises(S.SecretsError):
        S.encrypt("")


def test_wrong_key_is_refused_with_a_clear_error_and_no_value(keyfile, tmp_path, monkeypatch):
    token = S.encrypt(SENTINEL)
    other = tmp_path / "other.key"
    other.write_bytes(Fernet.generate_key())
    os.chmod(other, 0o600)
    monkeypatch.setenv("ALGOLAB_KEY_FILE", str(other))
    with pytest.raises(S.SecretsError) as err:
        S.decrypt(token)
    assert "wrong key" in str(err.value)
    assert SENTINEL not in str(err.value)
    assert err.value.__cause__ is None and err.value.__suppress_context__   # chained error hidden


def test_value_without_the_prefix_is_refused(keyfile):
    with pytest.raises(S.SecretsError):
        S.decrypt("not-an-encrypted-value")


# ---- key file rules ----

def test_missing_key_variable_is_refused(monkeypatch):
    monkeypatch.delenv("ALGOLAB_KEY_FILE", raising=False)
    with pytest.raises(S.SecretsError, match="ALGOLAB_KEY_FILE"):
        S.encrypt(SENTINEL)


def test_key_file_inside_the_repo_is_refused(monkeypatch):
    inside = REPO / "config" / "algolab.key"          # need not exist: the location alone is refused
    monkeypatch.setenv("ALGOLAB_KEY_FILE", str(inside))
    with pytest.raises(S.SecretsError, match="inside the repository"):
        S.encrypt(SENTINEL)


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_key_file_readable_by_others_is_refused(tmp_path, monkeypatch):
    key = tmp_path / "wide.key"
    key.write_bytes(Fernet.generate_key())
    os.chmod(key, 0o644)
    monkeypatch.setenv("ALGOLAB_KEY_FILE", str(key))
    with pytest.raises(S.SecretsError, match="permissions"):
        S.encrypt(SENTINEL)


def test_invalid_key_file_is_refused(tmp_path, monkeypatch):
    key = tmp_path / "bad.key"
    key.write_text("not a fernet key")
    os.chmod(key, 0o600)
    monkeypatch.setenv("ALGOLAB_KEY_FILE", str(key))
    with pytest.raises(S.SecretsError, match="not a valid"):
        S.encrypt(SENTINEL)


# ---- .env store and load ----

def test_store_secret_writes_ciphertext_and_keeps_other_lines(keyfile, env_file):
    S.store_secret(env_file, "MT5_PASSWORD", SENTINEL)
    text = env_file.read_text(encoding="utf-8")
    assert SENTINEL not in text
    assert "MT5_LOGIN=12345" in text and "MT5_SERVER=Demo-Server" in text
    assert text.count("MT5_PASSWORD=") == 1


def test_store_secret_refuses_keys_that_are_not_secrets(keyfile, env_file):
    with pytest.raises(S.SecretsError, match="not a secret key"):
        S.store_secret(env_file, "MT5_LOGIN", "999")


def test_plain_writer_refuses_secret_keys(keyfile, env_file):
    with pytest.raises(S.SecretsError, match="store_secret"):
        S.write_plain(env_file, {"MT5_PASSWORD": SENTINEL})
    assert SENTINEL not in env_file.read_text(encoding="utf-8")


def test_unlock_puts_decrypted_secret_into_the_environment(keyfile, env_file, monkeypatch):
    monkeypatch.delenv("MT5_PASSWORD", raising=False)
    S.store_secret(env_file, "MT5_PASSWORD", SENTINEL)
    S.unlock_env(env_file)
    assert os.environ["MT5_PASSWORD"] == SENTINEL
    monkeypatch.delenv("MT5_PASSWORD", raising=False)


def test_unlock_without_a_key_refuses_to_start(keyfile, env_file, monkeypatch):
    S.store_secret(env_file, "MT5_PASSWORD", SENTINEL)
    monkeypatch.delenv("ALGOLAB_KEY_FILE")
    with pytest.raises(S.SecretsError) as err:
        S.unlock_env(env_file)
    assert SENTINEL not in str(err.value)


def test_plain_secret_left_in_env_is_reported_not_used(keyfile, env_file, monkeypatch):
    monkeypatch.delenv("MT5_PASSWORD", raising=False)
    S.unlock_env(env_file)                       # plain MT5_PASSWORD in the file: not encrypted
    assert S.unplain_secrets(env_file) == ["MT5_PASSWORD"]


def test_duplicate_secret_lines_are_all_replaced(keyfile, env_file):
    env_file.write_text("MT5_PASSWORD=a\nMT5_LOGIN=1\nMT5_PASSWORD=b\n", encoding="utf-8")
    S.store_secret(env_file, "MT5_PASSWORD", SENTINEL)
    lines = [l for l in env_file.read_text(encoding="utf-8").splitlines() if l.startswith("MT5_PASSWORD=")]
    assert len(lines) == 1 and "ENC:" in lines[0]
    assert "MT5_LOGIN=1" in env_file.read_text(encoding="utf-8")


def test_crlf_line_endings_are_kept(keyfile, tmp_path):
    path = tmp_path / ".env"
    path.write_bytes(b"MT5_LOGIN=1\r\nMT5_PASSWORD=x\r\n")
    S.store_secret(path, "MT5_PASSWORD", SENTINEL)
    raw = path.read_bytes()
    assert raw.count(b"\r\n") == 2 and b"\n" not in raw.replace(b"\r\n", b"")


def test_missing_env_file_is_not_created(keyfile, tmp_path):
    with pytest.raises(S.SecretsError, match="does not exist"):
        S.store_secret(tmp_path / ".env", "MT5_PASSWORD", SENTINEL)
    assert not (tmp_path / ".env").exists()


def test_crash_between_temp_write_and_replace_leaves_the_old_file(keyfile, env_file, monkeypatch):
    before = env_file.read_bytes()

    def crash(src, dst):
        raise OSError("simulated power cut")

    monkeypatch.setattr(S.os, "replace", crash)
    with pytest.raises(OSError):
        S.store_secret(env_file, "MT5_PASSWORD", SENTINEL)
    assert env_file.read_bytes() == before
    assert [p.name for p in env_file.parent.iterdir() if p.name.endswith(".tmp")] == []


# ---- the value never leaks into logs or errors ----

def test_secret_never_appears_in_logs_or_errors(keyfile, env_file, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    monkeypatch.delenv("MT5_PASSWORD", raising=False)
    S.store_secret(env_file, "MT5_PASSWORD", SENTINEL)
    S.unlock_env(env_file)
    with pytest.raises(S.SecretsError) as err:
        S.write_plain(env_file, {"MT5_PASSWORD": SENTINEL})
    assert SENTINEL not in caplog.text
    assert SENTINEL not in str(err.value)
    monkeypatch.delenv("MT5_PASSWORD", raising=False)


# ---- repository hygiene ----

def test_real_env_is_git_ignored_and_the_template_is_not():
    import subprocess
    ignored = subprocess.run(["git", "check-ignore", "-q", ".env"], cwd=REPO).returncode
    template = subprocess.run(["git", "check-ignore", "-q", ".env.example"], cwd=REPO).returncode
    assert ignored == 0 and template == 1


def test_secret_status_names_plain_keys_and_never_values(keyfile, env_file):
    ok, detail = S.secret_status(env_file)
    assert not ok and "MT5_PASSWORD" in detail and SENTINEL not in detail
    S.store_secret(env_file, "MT5_PASSWORD", SENTINEL)
    assert S.secret_status(env_file)[0] is True


def test_cli_secret_set_stores_encrypted_and_prints_no_value(keyfile, env_file, monkeypatch, capsys):
    from algolab import cli
    import argparse
    import getpass
    monkeypatch.setattr(cli, "env_path", lambda: env_file)
    monkeypatch.setattr(getpass, "getpass", lambda prompt="": SENTINEL)
    rc = cli.cmd_secret(argparse.Namespace(rest=["set", "MT5_PASSWORD"]))
    out = capsys.readouterr().out
    assert rc == 0 and "stored MT5_PASSWORD" in out and SENTINEL not in out
    assert SENTINEL not in env_file.read_text(encoding="utf-8")


def test_cli_secret_refuses_non_secret_keys(keyfile, env_file, monkeypatch, capsys):
    from algolab import cli
    import argparse
    monkeypatch.setattr(cli, "env_path", lambda: env_file)
    assert cli.cmd_secret(argparse.Namespace(rest=["set", "MT5_LOGIN"])) == 2
