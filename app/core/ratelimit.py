"""Per-key request-rate limiting (STAGE-2-TASKS.md T2.5).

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


class RateLimiter(Protocol):
    def hit(self, key: Hashable, limit: int) -> RateDecision:
        """Count one request for ``key`` if it fits in the window."""
        ...


class SlidingWindowRateLimiter:
    """Sliding log: keeps the timestamps of accepted requests within the last ``window``."""

    def __init__(self, window_seconds: float = 60.0, clock: Callable[[], float] = time.monotonic):
        self._window = window_seconds
        self._clock = clock
        self._hits: dict[Hashable, deque[float]] = {}

    def hit(self, key: Hashable, limit: int) -> RateDecision:
        now = self._clock()
        hits = self._hits.setdefault(key, deque())
        while hits and hits[0] <= now - self._window:
            hits.popleft()
        if len(hits) >= limit:
            retry_after = hits[0] + self._window - now
            return RateDecision(False, max(1, math.ceil(retry_after)))
        hits.append(now)
        return RateDecision(True)
