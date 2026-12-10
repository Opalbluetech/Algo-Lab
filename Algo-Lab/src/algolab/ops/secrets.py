"""Encrypted secrets in .env: broker password, FF credentials and the depth feed key.

Values are stored as "ENC:<Fernet token>". The Fernet key lives in a file named by ALGOLAB_KEY_FILE. That file
must sit outside the repository and be readable by the owner only (POSIX). Without the key nothing decrypts,
and the program refuses to start when an encrypted value is present, rather than running without it.

Rules (each one fails closed):
- Secret values are never logged, returned in a summary, or put in an exception message. Errors name the KEY.
- A wrong key or a corrupted token raises SecretsError with no chained traceback.
- .env is written only through a temp file and os.replace, under one lock. A crash leaves the old file intact.
- A missing .env is an error, never created from one save (it would drop every other setting).
- Secret keys can be written only through store_secret, so a plain value cannot be written by accident.

Mirrors the guarantees of Algo-Pro's env writer, written here from scratch (not imported).
"""
from __future__ import annotations

import logging
import os
import re
import tempfile
import threading
from pathlib import Path
from typing import Mapping


log = logging.getLogger("algolab.secrets")

REPO_ROOT = Path(__file__).resolve().parents[3]
SECRET_KEYS = ("MT5_PASSWORD", "FF_LOGIN", "FF_PASSWORD", "DEPTH_FEED_KEY",
               "TELEGRAM_BOT_TOKEN", "ANTHROPIC_API_KEY", "OLLAMA_API_KEY")
PREFIX = "ENC:"
_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_MAX_VALUE_LEN = 4096
_LOCK = threading.RLock()


class SecretsError(ValueError):
    """A secrets operation was refused. The message names the key or the rule, never the value."""


def _key_path() -> Path:
    raw = os.getenv("ALGOLAB_KEY_FILE", "").strip()
    if not raw:
        raise SecretsError("ALGOLAB_KEY_FILE is not set: point it at the key file outside the repository")
    path = Path(raw).expanduser().resolve()
    try:
        path.relative_to(REPO_ROOT.resolve())
    except ValueError:
        pass
    else:
        raise SecretsError("ALGOLAB_KEY_FILE points inside the repository: move the key outside it")
    return path


def _lib():
    """cryptography is imported when a secret is actually used, so a missing package cannot stop the
    program from starting when no value is encrypted."""
    try:
        from cryptography import fernet
    except ImportError:
        raise SecretsError("the cryptography package is not installed (pip install cryptography)") from None
    return fernet


def _fernet():
    fernet = _lib()
    path = _key_path()
    if not path.is_file():
        raise SecretsError("the key file named by ALGOLAB_KEY_FILE does not exist")
    if os.name == "nt":
        log.warning("secrets: key file permissions are not checked on Windows; restrict it to your account")
    else:
        mode = path.stat().st_mode & 0o777
        if mode & 0o077:
            raise SecretsError(f"key file permissions are too wide ({oct(mode)}): use owner-only (chmod 600)")
    try:
        return fernet.Fernet(path.read_bytes().strip())
    except (ValueError, TypeError):
        raise SecretsError("the key file is not a valid Fernet key") from None


def is_encrypted(value: str) -> bool:
    return str(value).startswith(PREFIX)


def encrypt(value: str) -> str:
    if not isinstance(value, str) or value == "":
        raise SecretsError("refusing to encrypt an empty value")
    token = _fernet().encrypt(value.encode("utf-8")).decode("ascii")
    return PREFIX + token


def decrypt(stored: str) -> str:
    if not is_encrypted(stored):
        raise SecretsError("value is not encrypted (missing the ENC: prefix)")
    fernet = _fernet()
    lib = _lib()
    try:
        return fernet.decrypt(stored[len(PREFIX):].encode("ascii")).decode("utf-8")
    except (lib.InvalidToken, UnicodeError):
        raise SecretsError("cannot decrypt: wrong key or corrupted value") from None


def mask(value: str) -> str:
    """For display only: the last four characters, the rest hidden."""
    s = str(value)
    return "****" + s[-4:] if len(s) > 4 else "****"


# ---- .env writing ----

def _atomic_write(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix="." + path.name + "-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as stream:
            stream.write(text)
            stream.flush()
            try:
                os.fsync(stream.fileno())
            except OSError:
                pass
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _quote(value: str) -> str:
    if "'" not in value:
        return "'" + value + "'"
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _set_lines(path: Path, updates: Mapping[str, str]) -> None:
    """Set each key in place: the first assignment is replaced and any later duplicate is removed, because
    python-dotenv applies the last one. Line endings and every other line are kept. Written atomically."""
    with _LOCK:
        if not path.is_file():
            raise SecretsError(f"{path.name} does not exist; refusing to create it from one save")
        with open(path, encoding="utf-8", newline="") as fh:       # newline="": keep CRLF as it is
            content = fh.read()
        eol = "\r\n" if "\r\n" in content else "\n"
        lines = content.splitlines(keepends=True)
        for key, value in updates.items():
            pattern = re.compile(rf"^[ \t]*(?:export[ \t]+)?{re.escape(key)}[ \t]*=")
            new_line = f"{key}={_quote(value)}"
            positions = [i for i, line in enumerate(lines) if pattern.match(line)]
            if positions:
                first = positions[0]
                ending = lines[first][len(lines[first].rstrip("\r\n")):]
                lines[first] = new_line + ending
                for i in reversed(positions[1:]):
                    del lines[i]
            else:
                if lines and not lines[-1].endswith(("\n", "\r")):
                    lines[-1] += eol
                lines.append(new_line + eol)
        _atomic_write(path, "".join(lines))


def _check_key(key: str) -> None:
    if not _KEY_RE.match(key):
        raise SecretsError(f"refusing to write a malformed key: {key!r}")


def write_plain(path, updates: Mapping[str, str]) -> None:
    """Write non-secret keys. Secret keys are refused here: use store_secret."""
    path = Path(path)
    for key, value in updates.items():
        _check_key(key)
        if key in SECRET_KEYS:
            raise SecretsError(f"{key} is a secret: write it with store_secret, not write_plain")
        if not isinstance(value, str) or not value.strip():
            raise SecretsError(f"{key}: refusing to write an empty value")
        if "\n" in value or "\r" in value or "\x00" in value or len(value) > _MAX_VALUE_LEN:
            raise SecretsError(f"{key}: value contains a line break or is too long")
    if updates:
        _set_lines(path, updates)


def store_secret(path, key: str, value: str) -> None:
    """Encrypt one secret and write it to .env. Logs the key name only."""
    path = Path(path)
    if key not in SECRET_KEYS:
        raise SecretsError(f"{key} is not a secret key (secret keys: {', '.join(SECRET_KEYS)})")
    if "\n" in value or "\r" in value or "\x00" in value or len(value) > _MAX_VALUE_LEN:
        raise SecretsError(f"{key}: value contains a line break or is too long")
    _set_lines(path, {key: encrypt(value)})
    log.info("secrets: stored %s (encrypted)", key)


def unlock_env(path) -> list[str]:
    """Decrypt the secret keys in .env into os.environ. Returns the names that were unlocked.
    A plain (unencrypted) secret is left as it is; unplain_secrets() reports it. Refuses to start when an
    encrypted value cannot be decrypted."""
    path = Path(path)
    if not path.is_file():
        return []
    unlocked = []
    for key, raw in _parse(path).items():
        if key in SECRET_KEYS and is_encrypted(raw):
            os.environ[key] = decrypt(raw)
            unlocked.append(key)
    return unlocked


def unplain_secrets(path) -> list[str]:
    """Secret keys that are still plain text in .env (should be encrypted)."""
    path = Path(path)
    if not path.is_file():
        return []
    return [k for k, raw in _parse(path).items() if k in SECRET_KEYS and raw and not is_encrypted(raw)]


def _parse(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        key, _, value = s.partition("=")
        key = key.removeprefix("export ").strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        out[key] = value                      # the last assignment wins, as python-dotenv does
    return out


def secret_status(path) -> tuple[bool, str]:
    """For `doctor`: OK when no secret key is still plain text. Names the keys, never the values."""
    plain = unplain_secrets(path)
    if not plain:
        return True, "all secret keys encrypted (or absent)"
    return False, "plain text, run `algolab secret set KEY`: " + ", ".join(plain)
