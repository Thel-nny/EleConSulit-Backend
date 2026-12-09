

from collections import deque
from datetime import datetime, timedelta
from math import ceil
from threading import Lock

MAX_FAILURES = 5
WINDOW = timedelta(minutes=15)
_SWEEP_AT = 10_000  # forget old emails once this many are tracked


class LoginLimiter:
    def __init__(self) -> None:
        self._attempts: dict[str, deque[datetime]] = {}
        self._lock = Lock()

    def _recent(self, key: str, now: datetime) -> deque[datetime]:
        """The attempts for `key` inside the window (older ones are dropped)."""
        attempts = self._attempts.setdefault(key, deque())
        while attempts and attempts[0] <= now - WINDOW:
            attempts.popleft()
        return attempts

    def start_attempt(self, key: str, now: datetime) -> int:
        """Counts a sign-in attempt. Returns 0 if it may go ahead, otherwise the
        seconds to wait (the attempt is then not counted)."""
        with self._lock:
            if len(self._attempts) > _SWEEP_AT:
                self._sweep(now)
            attempts = self._recent(key, now)
            if len(attempts) >= MAX_FAILURES:
                return max(1, ceil((attempts[0] + WINDOW - now).total_seconds()))
            attempts.append(now)
            return 0

    def succeeded(self, key: str) -> None:
        with self._lock:
            self._attempts.pop(key, None)

    def clear(self) -> None:
        """For tests."""
        with self._lock:
            self._attempts.clear()

    def _sweep(self, now: datetime) -> None:
        for key in list(self._attempts):
            if not self._recent(key, now):
                del self._attempts[key]


login_limiter = LoginLimiter()


def wait_message(seconds: int) -> str:
    minutes = ceil(seconds / 60)
    unit = "minute" if minutes == 1 else "minutes"
    return f"Too many failed sign-in attempts. Please try again in {minutes} {unit}"
