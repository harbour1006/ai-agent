"""In-process sliding windows. Methods are synchronous on the gateway event loop."""

import math
import time
from collections import deque
from collections.abc import Callable

_WINDOW = 15 * 60


class LoginLimiter:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._failures: dict[tuple[str, str], deque[float]] = {}
        self._pending: dict[tuple[str, str], int] = {}
        self._cleanup_at = clock() + _WINDOW

    def reserve(self, source: str, account: str) -> int:
        """Return Retry-After, or reserve a slot until finish() (also for concurrent logins)."""
        now = self._clock()
        if now >= self._cleanup_at:
            self._failures = {k: v for k, v in self._failures.items() if v[-1] > now - _WINDOW}
            self._cleanup_at = now + _WINDOW
        retry = 0
        limits = {("source", source): 30, ("account", account): 5}
        for key, limit in limits.items():
            failures = self._failures.get(key, deque())
            while failures and failures[0] <= now - _WINDOW:
                failures.popleft()
            if not failures:
                self._failures.pop(key, None)
            if len(failures) >= limit:
                retry = max(retry, math.ceil(failures[0] + _WINDOW - now))
            elif len(failures) + self._pending.get(key, 0) >= limit:
                retry = max(retry, 1)
        if not retry:
            for key in limits:
                self._pending[key] = self._pending.get(key, 0) + 1
        return retry

    def finish(self, source: str, account: str, *, failed: bool) -> None:
        now = self._clock()
        for key in (("source", source), ("account", account)):
            self._pending[key] -= 1
            if not self._pending[key]:
                del self._pending[key]
            if failed:
                self._failures.setdefault(key, deque()).append(now)
