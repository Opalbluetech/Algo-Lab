"""Browser sessions for the dashboard: random tokens in memory, each valid for a fixed time.

Memory only, so a restart signs everyone out. Tokens are never written to disk or logged.
"""
from __future__ import annotations

import secrets
import threading
import time

COOKIE = "algolab_session"


class Sessions:
    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._until: dict[str, float] = {}
        self._lock = threading.Lock()

    def create(self, ttl_seconds: float) -> str:
        if ttl_seconds <= 0:
            raise ValueError("session length must be positive")
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._sweep()
            self._until[token] = self._clock() + float(ttl_seconds)
        return token

    def valid(self, token: str | None) -> bool:
        if not token:
            return False
        with self._lock:
            until = self._until.get(token)
            if until is None:
                return False
            if self._clock() >= until:
                del self._until[token]
                return False
            return True

    def drop(self, token: str | None) -> None:
        if token:
            with self._lock:
                self._until.pop(token, None)

    def drop_all(self) -> None:
        with self._lock:
            self._until.clear()

    def _sweep(self) -> None:
        now = self._clock()
        for token in [t for t, until in self._until.items() if now >= until]:
            del self._until[token]


store = Sessions()
