# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The LLM port with the middleware chain around it.

Every provider, whether Groq, a local model or a test double, gets the same tracing, cache,
fallback, rate limit, retry and fault layers, because they are applied here rather than in
any adapter.
"""

import hashlib
import json

from nutricart.domain.models import LLMRequest, LLMResponse
from nutricart.middleware.base import Call, Invoker
from nutricart.observability import semconv
from nutricart.observability.context import current_attempt
from nutricart.ports.llm import LLMProvider


def request_key(provider: str, request: LLMRequest, *, attempt: int = 1) -> str:
    """A digest of everything that shapes the reply, used as the cache and fixture key.

    An attempt after the first is part of the key, so a repeated evaluation attempt gets and
    records a reply of its own (pass^k) while the first attempt keeps every existing key.
    """
    keyed: dict[str, object] = {"provider": provider, "request": request.model_dump(mode="json")}
    if attempt > 1:
        keyed["attempt"] = attempt
    canonical = json.dumps(
        keyed,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class ManagedLLM:
    """An :class:`LLMProvider` whose every call runs through an :class:`Invoker`."""

    def __init__(self, provider: LLMProvider, invoker: Invoker) -> None:
        """Wrap ``provider``."""
        self._provider = provider
        self._invoker = invoker

    @property
    def name(self) -> str:
        """The wrapped provider's registry name."""
        return self._provider.name

    def complete(self, request: LLMRequest) -> LLMResponse:
        """Complete through the chain. Completions have no side effects, so retries are safe."""
        call = Call(
            service="llm",
            operation="complete",
            result_type=LLMResponse,
            idempotent=True,
            cache_key=request_key(self.name, request, attempt=current_attempt()),
            attributes={
                semconv.REQUEST_MODEL: request.model,
                semconv.PROMPT_HASH: request.prompt_hash,
            },
        )
        return self._invoker(call, lambda: self._provider.complete(request))
