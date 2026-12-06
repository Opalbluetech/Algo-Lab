"""Access control for both dashboards (the FastAPI page in api.py and the Dash page in app.py).

Why a password on every request: a reverse proxy makes requests arrive from 127.0.0.1, so binding to localhost
does not keep outsiders out. Every route therefore needs HTTP Basic auth with DASH_PASSWORD. Without that
setting, every request is refused and the dashboard stays locked.

Write actions (start trading, promote a candidate, edit prop rules) also need DASH_ALLOW_WRITES=true. Stopping
trading is always allowed once a request is authenticated, because stopping is the safe direction.
The username is ignored; only the password is checked."""
from __future__ import annotations

import base64
import binascii
import hmac
import json
import os
import threading
import time
from collections import deque
from pathlib import Path

REALM = 'Basic realm="AlgoLab", charset="UTF-8"'
LIMITS_FILE = Path(__file__).resolve().parents[3] / "config" / "dashboard.json"


class DashboardSecurityError(RuntimeError):
    pass


def configured_password() -> str:
    return os.getenv("DASH_PASSWORD", "")


def writes_enabled() -> bool:
    return os.getenv("DASH_ALLOW_WRITES", "false").strip().lower() == "true"


def is_authorized(header: str | None, password: str | None = None) -> bool:
    """True only when the Authorization header is Basic auth with the configured password. Fails closed:
    no configured password, a missing header, or a malformed header all return False."""
    expected = configured_password() if password is None else password
    if not expected or not header:
        return False
    parts = header.strip().split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "basic":
        return False
    try:
        decoded = base64.b64decode(parts[1], validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return False
    _, _, supplied = decoded.partition(":")
    return hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8"))


def require_password_for_start() -> None:
    """Called before a dashboard server starts. Refusing to start beats starting unlocked."""
    if not configured_password():
        raise DashboardSecurityError("DASH_PASSWORD is not set. Add it to .env before starting the dashboard.")


class LoginLimiter:
    """Global lockout for wrong passwords. The dashboard sits behind a reverse proxy, so every request comes from
    the same address and a per-client limit cannot tell callers apart. After max_failures wrong passwords within
    failure_window_seconds, every login is refused for lockout_seconds. This also locks out the owner; the
    cooldown is the price of failing closed. A restart clears it (the state is in memory)."""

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
        """Seconds until logins are accepted again; 0 when they are."""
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


def authenticate(header: str | None, limiter: LoginLimiter | None = None) -> tuple[bool, float]:
    """(ok, wait_seconds). While locked out, nothing is checked and wait_seconds is positive. Only a request that
    supplies credentials and gets them wrong counts as a failure; a browser's first request, with no credentials,
    does not."""
    lim = limiter or login_limiter()
    wait = lim.locked_for()
    if wait > 0:
        return False, wait
    if not header:
        return False, 0.0
    ok = is_authorized(header)
    if ok:
        lim.success()
    else:
        lim.failure()
    return ok, 0.0
