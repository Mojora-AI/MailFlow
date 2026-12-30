"""In-process sliding-window rate limiter.

Scope: this protects a *single* backend process and is the baseline required for
local development and small deployments.  A horizontally scaled deployment must
replace :class:`SlidingWindowRateLimiter` with a shared store (Redis or the
PostgreSQL advisory-lock variant described in ``docs/security/threat-model.md``);
the interface is kept deliberately small so that swap is a one-file change.
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class RateLimitDecision:
    allowed: bool
    retry_after_seconds: int


class SlidingWindowRateLimiter:
    def __init__(self, *, max_attempts: int, window_seconds: int) -> None:
        self._max_attempts = max_attempts
        self._window = window_seconds
        self._events: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str, *, now: float | None = None) -> RateLimitDecision:
        """Record an attempt and report whether it is allowed."""
        current = time.monotonic() if now is None else now
        with self._lock:
            bucket = self._events[key]
            cutoff = current - self._window
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self._max_attempts:
                retry_after = max(1, int(bucket[0] + self._window - current) + 1)
                return RateLimitDecision(allowed=False, retry_after_seconds=retry_after)
            bucket.append(current)
            return RateLimitDecision(allowed=True, retry_after_seconds=0)

    def reset(self, key: str) -> None:
        """Called after a successful login so a legitimate user is not punished."""
        with self._lock:
            self._events.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._events.clear()
