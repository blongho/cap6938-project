# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The interceptor contract every middleware implements (ADR-010).

A middleware receives a description of the call and a ``proceed`` callable for the rest of
the chain. Typing the result as a Pydantic model lets the cache serialize any port's
response without knowing the port.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

from pydantic import BaseModel

from nutricart.domain.models import ServiceName


@dataclass(frozen=True, slots=True, kw_only=True)
class Call[ResultT: BaseModel]:
    """What an adapter is about to do, as far as the middleware needs to know.

    Attributes:
        service: The port making the call; selects the rate limit and fault targets.
        operation: The port method, such as ``complete`` or ``search``.
        result_type: The model the call returns, used by the cache to decode a hit.
        idempotent: Only idempotent calls are retried.
        cache_key: A stable digest of the request, or ``None`` to bypass the cache.
    """

    service: ServiceName
    operation: str
    result_type: type[ResultT]
    idempotent: bool
    cache_key: str | None = None


class Middleware(Protocol):
    """One layer of the stack."""

    def __call__[ResultT: BaseModel](
        self, call: Call[ResultT], proceed: Callable[[], ResultT], /
    ) -> ResultT:
        """Do this layer's work around ``proceed``."""
        ...


class Invoker:
    """Runs a call through an ordered middleware chain; the first layer is outermost."""

    def __init__(self, middlewares: Sequence[Middleware]) -> None:
        """Create the chain from outermost to innermost."""
        self._middlewares = tuple(middlewares)

    @property
    def layers(self) -> tuple[Middleware, ...]:
        """The chain, outermost first."""
        return self._middlewares

    def __call__[ResultT: BaseModel](
        self, call: Call[ResultT], fn: Callable[[], ResultT]
    ) -> ResultT:
        """Invoke ``fn`` through every layer."""

        def dispatch(index: int) -> ResultT:
            if index == len(self._middlewares):
                return fn()
            return self._middlewares[index](call, lambda: dispatch(index + 1))

        return dispatch(0)
