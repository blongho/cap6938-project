# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Outermost layer: one span per call, covering cache hits and every retry attempt."""

from collections.abc import Callable

from opentelemetry.trace import Status, StatusCode, Tracer
from pydantic import BaseModel

from nutricart.domain.errors import ErrorCode, NutriCartError
from nutricart.domain.models import Usage
from nutricart.middleware.base import Call
from nutricart.observability import semconv
from nutricart.observability.context import current_run_id


class Tracing:
    """Opens a span named ``<service>.<operation>`` and records outcome, tokens and cost."""

    def __init__(self, tracer: Tracer) -> None:
        """Create the layer around an explicitly provided tracer."""
        self._tracer = tracer

    def __call__[ResultT: BaseModel](
        self, call: Call[ResultT], proceed: Callable[[], ResultT], /
    ) -> ResultT:
        """Run the rest of the chain inside a span."""
        with self._tracer.start_as_current_span(
            f"{call.service}.{call.operation}",
            record_exception=False,  # stack traces stay out of traces, like everywhere else
            set_status_on_exception=False,
        ) as span:
            span.set_attribute(semconv.SERVICE, call.service)
            span.set_attribute(semconv.OPERATION, call.operation)
            for name, value in call.attributes.items():
                span.set_attribute(name, value)
            if (run_id := current_run_id()) is not None:
                span.set_attribute(semconv.RUN_ID, run_id)
            try:
                result = proceed()
            except Exception as exc:
                code = exc.code if isinstance(exc, NutriCartError) else ErrorCode.INTERNAL_ERROR
                span.set_attribute(semconv.ERROR_CODE, code.value)
                span.set_attribute(semconv.ERROR_TYPE, type(exc).__name__)
                span.set_status(Status(StatusCode.ERROR))
                raise
            usage = getattr(result, "usage", None)
            if isinstance(usage, Usage):
                span.set_attribute(semconv.TOKENS_IN, usage.tokens_in)
                span.set_attribute(semconv.TOKENS_OUT, usage.tokens_out)
                span.set_attribute(semconv.COST_USD, str(usage.cost_usd))
            span.set_status(Status(StatusCode.OK))
            return result
