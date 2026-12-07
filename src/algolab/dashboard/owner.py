"""The owner account of the dashboard: username, password, one-time recovery codes and optional TOTP 2FA.

Stored in state/owner.json. Passwords and recovery codes are salted scrypt hashes, never plain text. The TOTP
secret is encrypted with the secrets key (ALGOLAB_KEY_FILE). Nothing here sends email. Recovery is by a recovery
code (made automatically at sign-up), or on the machine itself: `algolab owner reset-password`.
"""
from __future__ import annotations

import hashlib
import hmac
import io
import secrets as pysecrets
import threading
from pathlib import Path

from algolab.ops import secrets as S
from algolab.ops import state as st

FILE = "owner.json"
MIN_PASSWORD = 12
RECOVERY_COUNT = 10
_create_lock = threading.Lock()
SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1, "dklen": 32}


class OwnerError(ValueError):
    pass


def _path() -> Path:
    return st.STATE_DIR / FILE


def exists() -> bool:
    return _path().exists()


def _load() -> dict:
    if not _path().exists():
        raise OwnerError("no owner account yet: create it at /signup")
    try:
        import json
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise OwnerError(f"the owner file is unreadable ({e}); restore state/owner.json.bak or check the file") from e
    if not isinstance(data, dict) or "pw" not in data:
        raise OwnerError("the owner file is malformed")
    return data


def _save(data: dict) -> None:
    st.write_json(FILE, data)


def _hash(text: str, salt: bytes | None = None) -> dict:
    salt = salt or pysecrets.token_bytes(16)
    digest = hashlib.scrypt(text.encode("utf-8"), salt=salt, **SCRYPT)
    return {"salt": salt.hex(), "hash": digest.hex()}


def _check(text: str, record: dict) -> bool:
    try:
        salt = bytes.fromhex(record["salt"])
        expected = bytes.fromhex(record["hash"])
    except (KeyError, TypeError, ValueError):
        return False
    digest = hashlib.scrypt(text.encode("utf-8"), salt=salt, **SCRYPT)
    return hmac.compare_digest(digest, expected)


def _validate_password(password: str) -> None:
    if not isinstance(password, str) or len(password) < MIN_PASSWORD:
        raise OwnerError(f"the password must be at least {MIN_PASSWORD} characters")
    if len(password) > 256:
        raise OwnerError("the password is too long (256 characters at most)")


def _normalize_code(code: str) -> str:
    return "".join(ch for ch in str(code).upper() if ch.isalnum())


def _new_codes() -> list[str]:
    return [f"{pysecrets.token_hex(3).upper()}-{pysecrets.token_hex(3).upper()}" for _ in range(RECOVERY_COUNT)]


def _recovery_records(codes: list[str]) -> list[dict]:
    return [{**_hash(_normalize_code(c)), "used": False} for c in codes]


def create(username: str, password: str) -> list[str]:
    """Creates the owner account and returns the recovery codes. They are shown once, so the caller must show them."""
    username = (username or "").strip()
    if not username or len(username) > 64:
        raise OwnerError("choose a username (1 to 64 characters)")
    _validate_password(password)
    with _create_lock:
        if exists():
            raise OwnerError("the owner account already exists")
        codes = _new_codes()
        _save({"username": username, "pw": _hash(password), "recovery": _recovery_records(codes),
               "totp": {"enabled": False}})
    return codes


def verify_password(username: str, password: str) -> bool:
    """Both checks always run, so a wrong username takes as long as a wrong password."""
    try:
        data = _load()
    except OwnerError:
        return False
    same_user = hmac.compare_digest((username or "").encode("utf-8"), data.get("username", "").encode("utf-8"))
    same_pw = _check(password or "", data["pw"])
    return same_user and same_pw


def change_password(old_password: str, new_password: str) -> None:
    data = _load()
    if not _check(old_password or "", data["pw"]):
        raise OwnerError("the current password is wrong")
    _validate_password(new_password)
    data["pw"] = _hash(new_password)
    _save(data)


def set_password_on_this_machine(new_password: str) -> None:
    """For `algolab owner reset-password`: whoever can run it already has the machine, so no old password or
    recovery code is asked for. Open browser sessions end when the dashboard restarts."""
    data = _load()
    _validate_password(new_password)
    data["pw"] = _hash(new_password)
    _save(data)


def reset_with_recovery_code(code: str, new_password: str) -> bool:
    """Sets a new password when the recovery code is valid and unused. The code is then spent."""
    data = _load()
    _validate_password(new_password)
    wanted = _normalize_code(code)
    for record in data.get("recovery", []):
        if record.get("used"):
            continue
        if _check(wanted, record):
            record["used"] = True
            data["pw"] = _hash(new_password)
            _save(data)
            return True
    return False


def recovery_codes_left() -> int:
    try:
        return sum(1 for r in _load().get("recovery", []) if not r.get("used"))
    except OwnerError:
        return 0


def regenerate_recovery_codes(password: str) -> list[str]:
    data = _load()
    if not _check(password or "", data["pw"]):
        raise OwnerError("the password is wrong")
    codes = _new_codes()
    data["recovery"] = _recovery_records(codes)
    _save(data)
    return codes


# ---- TOTP 2FA (optional)

def totp_enabled() -> bool:
    try:
        return _load().get("totp", {}).get("enabled") is True
    except OwnerError:
        return False


def _totp(secret_b32: str):
    import pyotp
    return pyotp.TOTP(secret_b32)


def _secret(data: dict) -> str:
    return S.decrypt(data["totp"]["secret_enc"])


def totp_setup(password: str) -> dict:
    """Creates a new TOTP secret (not active until confirmed) and returns what the user scans: the QR code (SVG)
    and the secret in text, for apps that cannot scan."""
    import pyotp
    import qrcode
    import qrcode.image.svg
    data = _load()
    if not _check(password or "", data["pw"]):
        raise OwnerError("the password is wrong")
    secret_b32 = pyotp.random_base32()
    data["totp"] = {"enabled": False, "pending_enc": S.encrypt(secret_b32)}
    _save(data)
    uri = pyotp.TOTP(secret_b32).provisioning_uri(name=data["username"], issuer_name="AlgoLab")
    buf = io.BytesIO()
    qrcode.make(uri, image_factory=qrcode.image.svg.SvgPathImage).save(buf)
    svg = buf.getvalue().decode("utf-8")
    return {"secret": secret_b32, "uri": uri, "qr_svg": svg}


def totp_confirm(code: str) -> None:
    """Activates the pending secret once the user proves the app shows the right codes."""
    data = _load()
    pending = data.get("totp", {}).get("pending_enc")
    if not pending:
        raise OwnerError("start the 2FA set-up first")
    secret_b32 = S.decrypt(pending)
    if not _totp(secret_b32).verify(str(code).strip(), valid_window=1):
        raise OwnerError("that code is not right: check the time on your phone and try the next code")
    data["totp"] = {"enabled": True, "secret_enc": S.encrypt(secret_b32)}
    _save(data)


def check_totp(code: str) -> bool:
    """True when 2FA is off, or when the code is right. Accepts one step of clock drift either way."""
    data = _load()
    if data.get("totp", {}).get("enabled") is not True:
        return True
    try:
        return bool(_totp(_secret(data)).verify(str(code or "").strip(), valid_window=1))
    except (KeyError, ValueError, TypeError):
        return False


def totp_disable(password: str, code: str) -> None:
    data = _load()
    if not _check(password or "", data["pw"]):
        raise OwnerError("the password is wrong")
    if not check_totp(code):
        raise OwnerError("the 2FA code is not right")
    data["totp"] = {"enabled": False}
    _save(data)


def status() -> dict:
    if not exists():
        return {"exists": False, "totp_enabled": False, "recovery_left": 0}
    try:
        data = _load()
    except OwnerError:
        return {"exists": True, "totp_enabled": False, "recovery_left": 0, "unreadable": True}
    return {"exists": True, "username": data.get("username", ""),
            "totp_enabled": data.get("totp", {}).get("enabled") is True,
            "recovery_left": sum(1 for r in data.get("recovery", []) if not r.get("used"))}
