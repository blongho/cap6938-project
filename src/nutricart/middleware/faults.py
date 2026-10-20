# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Seeded fault injection: timeouts, 429s, 5xx and malformed responses.

Placed innermost, directly around the adapter, so every injected fault exercises the same
retry path a real one would. Offline, the committed fixtures stand in for the adapter, so the
demo's fault scenario recovers through the same path without a network.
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
from nutricart.domain.models import FaultKind
from nutricart.middleware.base import Call
from nutricart.observability import semconv
from nutricart.observability.context import current_run_id


class FaultInjector:
    """Raises a configured fault with its probability, before the adapter is reached."""

    def __init__(self, policy: FaultPolicy, *, rng: random.Random) -> None:
        """Create the layer.

        Args:
            policy: The script, probabilities and target ports.
            rng: A seeded generator, so a fault sequence can be replayed exactly.
        """
        self._policy = policy
        self._rng = rng
        self._run: str | None = None
        self._scripted = 0

    def draw(self, service: str) -> ExternalServiceError | None:
        """Decide this call's fault, if any.

        The run's next scripted fault comes first. After the script, exactly one random draw
        is made per call. The script restarts whenever a new run begins.
        """
        if (run := current_run_id()) != self._run:
            self._run, self._scripted = run, 0
        if self._scripted < len(self._policy.script):
            self._scripted += 1
            return self._fault(self._policy.script[self._scripted - 1], service)
        roll = self._rng.random()
        threshold = 0.0
        odds: tuple[tuple[float, FaultKind], ...] = (
            (self._policy.p_timeout, "timeout"),
            (self._policy.p_rate_limit, "rate_limit"),
            (self._policy.p_server_error, "server_error"),
            (self._policy.p_malformed, "malformed"),
        )
        for probability, kind in odds:
            threshold += probability
            if roll < threshold:
                return self._fault(kind, service)
        return None

    def _fault(self, kind: FaultKind, service: str) -> ExternalServiceError:
        match kind:
            case "timeout":
                return ExternalTimeout(service)
            case "rate_limit":
                return ExternalRateLimited(service, retry_after_s=self._policy.retry_after_s)
            case "server_error":
                return ExternalUnavailable(service)
            case "malformed":
                return ExternalMalformedResponse(service)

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
