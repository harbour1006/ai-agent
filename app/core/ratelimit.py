"""Single-instance joint Key/customer sliding windows.

Interface + in-memory implementation (single instance); a Redis implementation can replace it
later without touching callers.
"""

import math
import time
from collections import deque
from collections.abc import Callable, Hashable
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class RateDecision:
    allowed: bool
    retry_after_seconds: int = 0
    customer: bool = False


class RateLimiter(Protocol):
    def admit(
        self, key: Hashable, limit: int, customer: Hashable, total: int | None
    ) -> RateDecision: ...
    def hit(self, key: Hashable, limit: int) -> RateDecision:
        """Count one request for ``key`` if it fits in the window."""
        ...


class SlidingWindowRateLimiter:
    """Sliding log: keeps the timestamps of accepted requests within the last ``window``."""

    def __init__(self, window_seconds: float = 60.0, clock: Callable[[], float] = time.monotonic):
        self._window = window_seconds
        self._clock = clock
        self._hits: dict[Hashable, deque[float]] = {}

    def _window_for(self, key, now):
        hits = self._hits.setdefault(key, deque())
        while hits and hits[0] <= now - self._window:
            hits.popleft()
        return hits

    def hit(self, key: Hashable, limit: int) -> RateDecision:
        return self._reserve([(key, limit, False)])

    def admit(
        self, key: Hashable, limit: int, customer: Hashable, total: int | None
    ) -> RateDecision:
        # Include unconfigured customers so enabling a policy cannot reset a busy window.
        return self._reserve([(key, limit, False), (("customer", customer), total, True)])

    def _reserve(self, limits):
        now = self._clock()
        windows = []
        for key, limit, shared in limits:
            hits = self._window_for(key, now)
            if limit is not None and len(hits) >= limit:
                retry = hits[len(hits) - limit] + self._window - now
                return RateDecision(False, max(1, math.ceil(retry)), shared)
            windows.append(hits)
        for hits in windows:
            hits.append(now)
        return RateDecision(True)
