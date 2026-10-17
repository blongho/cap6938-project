# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Builds the middleware chain for one port in the order fixed by system design §6.

``tracing → cache → rate limit → retry → faults → adapter``: tracing sees everything, a
cache hit costs nothing, and injected faults go through the real retry path.
"""

import time
from collections.abc import Callable

from opentelemetry.trace import Tracer

from nutricart.config import Settings
from nutricart.determinism import derive_rng
from nutricart.domain.models import ServiceName
from nutricart.middleware.base import Invoker, Middleware
from nutricart.middleware.cache import Cache, CacheStore
from nutricart.middleware.faults import FaultInjector
from nutricart.middleware.ratelimit import RateLimit, TokenBucket
from nutricart.middleware.retry import Retry
from nutricart.middleware.tracing import Tracing


def build_invoker(
    settings: Settings,
    service: ServiceName,
    *,
    tracer: Tracer | None,
    cache_store: CacheStore | None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> Invoker:
    """Compose the chain for ``service`` from settings.

    Args:
        settings: Source of every policy.
        service: The port the chain wraps.
        tracer: ``None`` when tracing is disabled.
        cache_store: ``None`` for ports whose responses must never be cached.
        sleep: Injected so tests do not wait.
        clock: Injected so tests control time.

    Returns:
        The invoker an adapter routes each outbound call through.
    """
    layers: list[Middleware] = []
    if tracer is not None:
        layers.append(Tracing(tracer))
    if cache_store is not None and settings.cache.policy != "off":
        layers.append(Cache(cache_store, settings.cache.policy))
    limit = settings.rate_limits.for_service(service)
    layers.append(
        RateLimit(
            TokenBucket(rate_per_s=limit.rate_per_s, burst=limit.burst, clock=clock),
            max_wait_s=limit.max_wait_s,
            sleep=sleep,
        )
    )
    layers.append(
        Retry(settings.retry, rng=derive_rng(settings.seed, f"retry.{service}"), sleep=sleep)
    )
    if settings.faults.enabled and service in settings.faults.services:
        layers.append(
            FaultInjector(settings.faults, rng=derive_rng(settings.seed, f"faults.{service}"))
        )
    return Invoker(layers)
