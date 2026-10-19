# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The interceptor contract every middleware implements.

A middleware receives a description of the call and a ``proceed`` callable for the rest of
the chain. Typing the result as a Pydantic model lets the cache serialize any port's
response without knowing the port.
"""

import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol

from pydantic import BaseModel, JsonValue

from nutricart.domain.models import ServiceName


def request_key(provider: str, operation: str, arguments: Mapping[str, JsonValue]) -> str:
    """A digest of the provider, the operation and its arguments: the cache and fixture key.

    Ports whose replies are a pure function of their arguments use it, so a stored response
    always answers exactly the call it was stored for.
    """
    canonical = json.dumps(
        {"provider": provider, "operation": operation, "arguments": arguments},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True, kw_only=True)
class Call[ResultT: BaseModel]:
    """What an adapter is about to do, as far as the middleware needs to know.

    Attributes:
        service: The port making the call; selects the rate limit and fault targets.
        operation: The port method, such as ``complete`` or ``search``.
        result_type: The model the call returns, used by the cache to decode a hit.
        idempotent: Only idempotent calls are retried.
        cache_key: A stable digest of the request, or ``None`` to bypass the cache.
        attributes: Extra span attributes, such as the model and prompt hash. Never secrets
            or untrusted text.
    """

    service: ServiceName
    operation: str
    result_type: type[ResultT]
    idempotent: bool
    cache_key: str | None = None
    attributes: Mapping[str, str | int | float | bool] = field(default_factory=dict)

    @property
    def namespace(self) -> str:
        """Where this call's responses are stored, such as ``llm.complete``."""
        return f"{self.service}.{self.operation}"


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
