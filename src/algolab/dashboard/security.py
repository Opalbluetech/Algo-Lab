"""Access control for both dashboards (the FastAPI page in api.py and the Dash page in app.py).

Who gets in: the owner account (owner.py). A browser signs in on /login and then holds a session cookie
(sessions.py). Scripts may send HTTP Basic with the owner's username and password, but only while 2FA is off,
because a Basic header cannot carry a 2FA code.

Why a login on every request: a reverse proxy makes requests arrive from 127.0.0.1, so binding to localhost
does not keep outsiders out.

Write actions (start trading, promote a candidate, edit prop rules) also need DASH_ALLOW_WRITES=true. Stopping
trading is always allowed once a request is authenticated, because stopping is the safe direction."""
from __future__ import annotations

import base64
import binascii
import json
import os
import threading
import time
from collections import deque
from pathlib import Path

from algolab.dashboard import owner
from algolab.dashboard import sessions

REALM = 'Basic realm="AlgoLab", charset="UTF-8"'
LIMITS_FILE = Path(__file__).resolve().parents[3] / "config" / "dashboard.json"
WRONG = "the username, password or 2FA code is not right"


class DashboardSecurityError(RuntimeError):
    pass


def writes_enabled() -> bool:
    return os.getenv("DASH_ALLOW_WRITES", "false").strip().lower() == "true"


def session_seconds() -> float:
    return float(json.loads(LIMITS_FILE.read_text(encoding="utf-8"))["session_hours"]) * 3600


def _basic_ok(header: str | None) -> bool:
    """Basic auth with the owner's username and password. Off while 2FA is on. Fails closed."""
    if not header or not owner.exists() or owner.totp_enabled():
        return False
    parts = header.strip().split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "basic":
        return False
    try:
        decoded = base64.b64decode(parts[1], validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return False
    user, _, supplied = decoded.partition(":")
    return owner.verify_password(user, supplied)


def owner_missing_notice() -> str | None:
    """Text for the log when the dashboard starts before anyone has signed up. The dashboard still starts:
    the first visit is sent to /signup."""
    if owner.exists():
        return None
    return "no owner account yet: open the dashboard and sign up at /signup"


class LoginLimiter:
    """Global lockout for wrong credentials (passwords, 2FA codes, recovery codes). The dashboard sits behind a
    reverse proxy, so every request comes from the same address and a per-client limit cannot tell callers
    apart. After max_failures wrong attempts within failure_window_seconds, every attempt is refused for
    lockout_seconds. This also locks out the owner; the cooldown is the price of failing closed. A restart
    clears it (the state is in memory)."""

    def __init__(self, max_failures: int, window_seconds: float, lockout_seconds: float, clock=time.monotonic):
        if max_failures < 1 or window_seconds <= 0 or lockout_seconds <= 0:
            raise ValueError("login limits must be positive")
        self.max_failures = int(max_failures)
        self.window = float(window_seconds)
        self.lockout = float(lockout_seconds)
        self._clock = clock
        self._failures: deque[float] = deque()
        self._locked_until = 0.0
        self._lock = threading.Lock()

    def locked_for(self) -> float:
        """Seconds until attempts are accepted again; 0 when they are."""
        with self._lock:
            return max(self._locked_until - self._clock(), 0.0)

    def failure(self) -> None:
        with self._lock:
            now = self._clock()
            self._failures.append(now)
            while self._failures and now - self._failures[0] > self.window:
                self._failures.popleft()
            if len(self._failures) >= self.max_failures:
                self._locked_until = now + self.lockout
                self._failures.clear()

    def success(self) -> None:
        with self._lock:
            self._failures.clear()


_limiter: LoginLimiter | None = None


def login_limiter() -> LoginLimiter:
    global _limiter
    if _limiter is None:
        cfg = json.loads(LIMITS_FILE.read_text(encoding="utf-8"))
        _limiter = LoginLimiter(cfg["max_failed_logins"], cfg["failure_window_seconds"], cfg["lockout_seconds"])
    return _limiter


def authenticate(header: str | None, cookie: str | None = None,
                 limiter: LoginLimiter | None = None) -> tuple[bool, float]:
    """(ok, wait_seconds) for a request to a protected route. A valid session cookie passes. Wrong Basic
    credentials count as failures; a request with no credentials does not."""
    lim = limiter or login_limiter()
    wait = lim.locked_for()
    if wait > 0:
        return False, wait
    if sessions.store.valid(cookie):
        return True, 0.0
    if not header:
        return False, 0.0
    ok = _basic_ok(header)
    if ok:
        lim.success()
    else:
        lim.failure()
    return ok, 0.0


def login(username: str, password: str, code: str = "",
          limiter: LoginLimiter | None = None) -> tuple[str | None, float]:
    """(session token, 0) on success; (None, 0) on wrong details; (None, wait) while locked out."""
    lim = limiter or login_limiter()
    wait = lim.locked_for()
    if wait > 0:
        return None, wait
    good = owner.exists() and owner.verify_password(username, password) and owner.check_totp(code)
    if not good:
        lim.failure()
        return None, 0.0
    lim.success()
    return sessions.store.create(session_seconds()), 0.0


def recover(recovery_code: str, new_password: str, totp: str = "",
            limiter: LoginLimiter | None = None) -> tuple[bool, float]:
    """Sets a new password with a recovery code (and the 2FA code when 2FA is on). Every session is signed
    out afterwards. A weak new password raises OwnerError before anything is spent."""
    lim = limiter or login_limiter()
    wait = lim.locked_for()
    if wait > 0:
        return False, wait
    if not owner.exists():
        return False, 0.0
    if not owner.check_totp(totp):
        lim.failure()
        return False, 0.0
    if not owner.reset_with_recovery_code(recovery_code, new_password):
        lim.failure()
        return False, 0.0
    lim.success()
    sessions.store.drop_all()
    return True, 0.0
