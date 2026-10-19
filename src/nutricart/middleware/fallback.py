# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Falls back to a committed response when a live call still fails after its retries.

It sits outside rate limiting and retry, so it acts only once those have given up, and only
on failures that are about availability: timeouts, rate limits, server errors and malformed
replies. A refusal such as a rejected key is never hidden. The stored response answers the
identical request, because the cache key is a digest of everything that shapes the reply.
"""

import logging
from collections.abc import Callable

from opentelemetry import trace
from pydantic import BaseModel, ValidationError

from nutricart.domain.errors import ExternalServiceError
from nutricart.middleware.base import Call
from nutricart.middleware.cache import CacheStore
from nutricart.observability import semconv

_log = logging.getLogger(__name__)


class FixtureFallback:
    """Answers from the fixtures when the live path fails for a retryable reason."""

    def __init__(self, fixtures: CacheStore) -> None:
        """Create the layer over the committed fixture store."""
        self._fixtures = fixtures

    def __call__[ResultT: BaseModel](
        self, call: Call[ResultT], proceed: Callable[[], ResultT], /
    ) -> ResultT:
        """Run the live path; on a retryable failure, use the fixture if one exists."""
        try:
            return proceed()
        except ExternalServiceError as exc:
            if not exc.retryable or call.cache_key is None:
                raise
            stored = self._fixtures.get(call.namespace, call.cache_key)
            if stored is None:
                raise
            try:
                result = call.result_type.model_validate_json(stored)
            except ValidationError:
                raise exc from None
            span = trace.get_current_span()
            span.set_attribute(semconv.FALLBACK, True)
            span.add_event(semconv.EVENT_FALLBACK, {"error_code": exc.code.value})
            _log.warning(
                "fallback.fixture",
                extra={"fields": {"namespace": call.namespace, "error_code": exc.code.value}},
            )
            return result
