# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Seeded fault injection: timeouts, 429s, 5xx and malformed responses (system design §6).

Placed innermost, directly around the adapter, so every injected fault exercises the same
retry path a real one would.
"""

import random
from collections.abc import Callable

from opentelemetry import trace
from pydantic import BaseModel

from nutricart.config import FaultPolicy
from nutricart.domain.errors import (
    ExternalMalformedResponse,
    ExternalRateLimited,
    ExternalServiceError,
    ExternalTimeout,
    ExternalUnavailable,
)
from nutricart.middleware.base import Call
from nutricart.observability import semconv


class FaultInjector:
    """Raises a configured fault with its probability, before the adapter is reached."""

    def __init__(self, policy: FaultPolicy, *, rng: random.Random) -> None:
        """Create the layer.

        Args:
            policy: Probabilities and target ports.
            rng: A seeded generator, so a fault sequence can be replayed exactly.
        """
        self._policy = policy
        self._rng = rng

    def draw(self, service: str) -> ExternalServiceError | None:
        """Decide this call's fault, if any. Exactly one random draw per call."""
        roll = self._rng.random()
        threshold = 0.0
        for probability, fault in (
            (self._policy.p_timeout, lambda: ExternalTimeout(service)),
            (
                self._policy.p_rate_limit,
                lambda: ExternalRateLimited(service, retry_after_s=self._policy.retry_after_s),
            ),
            (self._policy.p_server_error, lambda: ExternalUnavailable(service)),
            (self._policy.p_malformed, lambda: ExternalMalformedResponse(service)),
        ):
            threshold += probability
            if roll < threshold:
                return fault()
        return None

    def __call__[ResultT: BaseModel](
        self, call: Call[ResultT], proceed: Callable[[], ResultT], /
    ) -> ResultT:
        """Inject a fault for targeted ports, otherwise proceed."""
        if call.service in self._policy.services and (fault := self.draw(call.service)):
            trace.get_current_span().add_event(
                semconv.EVENT_FAULT, {"error_code": fault.code.value}
            )
            raise fault
        return proceed()
