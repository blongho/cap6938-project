# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Bounded retry with exponential backoff and full jitter, for idempotent calls only.

Faults are injected inside this layer, so evaluation measures real recovery (system design
§6). A provider's ``Retry-After`` is honoured up to the configured ceiling.
"""

import random
import time
from collections.abc import Callable

from opentelemetry import trace
from pydantic import BaseModel

from nutricart.config import RetryPolicy
from nutricart.domain.errors import ExternalServiceError
from nutricart.middleware.base import Call
from nutricart.observability import semconv


class Retry:
    """Retries retryable external errors, never more than ``max_attempts`` in total."""

    def __init__(
        self,
        policy: RetryPolicy,
        *,
        rng: random.Random,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """Create the layer.

        Args:
            policy: Attempt limit and delay bounds.
            rng: A seeded generator, so jitter is reproducible.
            sleep: Injected so tests do not wait.
        """
        self._policy = policy
        self._rng = rng
        self._sleep = sleep

    def delay_for(self, attempt: int, error: ExternalServiceError) -> float:
        """Seconds to wait after failed attempt number ``attempt`` (1-based)."""
        ceiling = min(self._policy.max_delay_s, self._policy.base_delay_s * 2 ** (attempt - 1))
        delay = self._rng.uniform(0.0, ceiling)
        if error.retry_after_s is not None:
            delay = max(delay, min(error.retry_after_s, self._policy.max_delay_s))
        return delay

    def __call__[ResultT: BaseModel](
        self, call: Call[ResultT], proceed: Callable[[], ResultT], /
    ) -> ResultT:
        """Run the rest of the chain, retrying what is safe to retry."""
        span = trace.get_current_span()
        max_attempts = self._policy.max_attempts if call.idempotent else 1
        attempt = 1
        while True:
            span.set_attribute(semconv.ATTEMPT, attempt)
            try:
                return proceed()
            except ExternalServiceError as exc:
                if not exc.retryable or attempt >= max_attempts:
                    raise
                delay = self.delay_for(attempt, exc)
                span.add_event(
                    semconv.EVENT_RETRY,
                    {"attempt": attempt, "error_code": exc.code.value, "delay_s": round(delay, 3)},
                )
                self._sleep(delay)
                attempt += 1
