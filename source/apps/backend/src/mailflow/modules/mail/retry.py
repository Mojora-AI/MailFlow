"""Retry policy for Graph calls.

Separated from the sync engine so it can be tested without a database and
without wall-clock time: the sleep function is injected, so a test asserts the
*schedule* rather than waiting for it.

Policy:

* honour ``Retry-After`` exactly when Graph sends one - it knows better than our
  backoff curve;
* otherwise exponential backoff with full jitter, capped;
* retry only transient failures (429, 5xx, transport errors);
* never retry an authorization or a not-found failure - the answer will not
  change, and retrying a 403 looks like an attack to the other side.
"""

from __future__ import annotations

import asyncio
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TypeVar

from mailflow.core.config import Settings
from mailflow.core.logging import get_logger
from mailflow.modules.integrations.microsoft.errors import GraphApiError

logger = get_logger(__name__)

T = TypeVar("T")

Sleeper = Callable[[float], Awaitable[None]]


@dataclass
class RetryOutcome:
    attempts: int = 0
    throttled: int = 0
    #: The delays that were actually waited, in order. Tests assert on this.
    waits: list[float] = field(default_factory=list)


class RetryPolicy:
    def __init__(
        self,
        settings: Settings,
        *,
        sleeper: Sleeper | None = None,
        jitter: Callable[[float], float] | None = None,
    ) -> None:
        self.max_retries = settings.mail_sync_max_retries
        self.base = settings.mail_sync_backoff_base_seconds
        self.maximum = settings.mail_sync_backoff_max_seconds
        self._sleep: Sleeper = sleeper or asyncio.sleep
        # Full jitter: uniform in [0, computed]. Deterministic in tests by
        # injecting `lambda value: value`.
        self._jitter = jitter or (lambda value: random.uniform(0, value))  # noqa: S311

    def backoff_for(self, attempt: int) -> float:
        """Delay before retry number ``attempt`` (1-based), before jitter."""
        return min(self.base * (2 ** (attempt - 1)), self.maximum)

    async def run(
        self, operation: Callable[[], Awaitable[T]], *, outcome: RetryOutcome | None = None
    ) -> T:
        record = outcome or RetryOutcome()
        attempt = 0

        while True:
            attempt += 1
            record.attempts = attempt
            try:
                return await operation()
            except GraphApiError as error:
                failure = error.as_failure()
                if not failure.retryable or attempt > self.max_retries:
                    raise

                if error.status_code == 429:
                    record.throttled += 1

                # Retry-After wins: Graph is telling us how long it wants.
                if failure.retry_after_seconds is not None:
                    delay = float(failure.retry_after_seconds)
                else:
                    delay = self._jitter(self.backoff_for(attempt))

                delay = min(delay, self.maximum)
                record.waits.append(delay)
                logger.info(
                    "retrying microsoft graph call",
                    extra={
                        "error_code": failure.code,
                        "attempt": attempt,
                        "delay_seconds": round(delay, 3),
                    },
                )
                await self._sleep(delay)
