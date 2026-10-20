# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Builds the middleware chain for one port, always in the same order.

``tracing → cache → fallback → rate limit → retry → faults → adapter``: tracing sees
everything, a cache hit costs nothing, the fixture fallback acts only after retries have
given up, and injected faults go through the real retry path.

Offline with faults on, the cache moves below the faults (``… → retry → faults → cache``):
the committed fixtures are then what the faults stand in front of, as a live service would
be, so the demo's fault scenario retries and recovers without a network (ADR-045).
"""

import time
from collections.abc import Callable

from opentelemetry.trace import Tracer

from nutricart.config import Settings
from nutricart.determinism import derive_rng
from nutricart.domain.models import ServiceName
from nutricart.middleware.base import Invoker, Middleware
from nutricart.middleware.cache import (
    Cache,
    CacheStore,
    FixtureStore,
    SqliteCacheStore,
    TieredStore,
)
from nutricart.middleware.fallback import FixtureFallback
from nutricart.middleware.faults import FaultInjector
from nutricart.middleware.ratelimit import RateLimit, TokenBucket
from nutricart.middleware.retry import Retry
from nutricart.middleware.tracing import Tracing


def build_fixture_store(settings: Settings) -> FixtureStore:
    """The committed fixtures that offline mode replays and live mode falls back to."""
    return FixtureStore(settings.resolve(settings.paths.fixtures_dir))


def build_cache_store(settings: Settings) -> CacheStore:
    """The store behind the cache layer for the current mode.

    Offline mode reads only the committed fixtures. The other modes read the fixtures, then
    the local cache, and write new responses to the local cache, or to the fixtures while
    recording.
    """
    fixtures = build_fixture_store(settings)
    if settings.mode == "offline":
        return fixtures
    local = SqliteCacheStore(
        settings.resolve(settings.paths.cache_db), busy_timeout_s=settings.cache.busy_timeout_s
    )
    writer: CacheStore = fixtures if settings.cache.record_fixtures else local
    return TieredStore(readers=(fixtures, local), writer=writer)


def build_invoker(
    settings: Settings,
    service: ServiceName,
    *,
    tracer: Tracer | None,
    cache_store: CacheStore | None,
    fallback_store: CacheStore | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> Invoker:
    """Compose the chain for ``service`` from settings.

    Args:
        settings: Source of every policy.
        service: The port the chain wraps.
        tracer: ``None`` when tracing is disabled.
        cache_store: ``None`` for ports whose responses must never be cached.
        fallback_store: The committed fixtures to fall back to, or ``None`` for no fallback.
            Ignored offline, where the cache already answers only from fixtures.
        sleep: Injected so tests do not wait.
        clock: Injected so tests control time.

    Returns:
        The invoker an adapter routes each outbound call through.
    """
    layers: list[Middleware] = []
    if tracer is not None:
        layers.append(Tracing(tracer))
    faults = settings.faults.enabled and service in settings.faults.services
    cache = (
        Cache(cache_store, settings.cache.policy)
        if cache_store is not None and settings.cache.policy != "off"
        else None
    )
    cache_below_faults = faults and settings.mode == "offline"
    if cache is not None and not cache_below_faults:
        layers.append(cache)
    if (
        fallback_store is not None
        and settings.cache.fixture_fallback
        and settings.mode != "offline"
    ):
        layers.append(FixtureFallback(fallback_store))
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
    if faults:
        layers.append(
            FaultInjector(settings.faults, rng=derive_rng(settings.seed, f"faults.{service}"))
        )
    if cache is not None and cache_below_faults:
        layers.append(cache)
    return Invoker(layers)
