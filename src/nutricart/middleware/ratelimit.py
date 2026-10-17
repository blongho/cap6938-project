# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Token buckets: one per outbound port, and a bounded set per inbound API client."""

import threading
import time
from collections import OrderedDict
from collections.abc import Callable

from opentelemetry import trace
from pydantic import BaseModel

from nutricart.domain.errors import ExternalRateLimited
from nutricart.middleware.base import Call
from nutricart.observability import semconv


class TokenBucket:
    """A thread-safe token bucket with an injectable clock for deterministic tests."""

    def __init__(
        self, *, rate_per_s: float, burst: int, clock: Callable[[], float] = time.monotonic
    ) -> None:
        """Create a full bucket.

        Args:
            rate_per_s: Tokens added per second.
            burst: Bucket capacity, the largest burst allowed after idling.
            clock: Monotonic seconds.
        """
        self._rate = rate_per_s
        self._capacity = float(burst)
        self._tokens = float(burst)
        self._clock = clock
        self._updated = clock()
        self._lock = threading.Lock()

    def try_acquire(self) -> float:
        """Take a token if one is available.

        Returns:
            ``0.0`` when a token was taken, otherwise the seconds until one will be. Nothing
            is reserved on refusal, so a caller that gives up leaves no debt behind.
        """
        with self._lock:
            now = self._clock()
            self._tokens = min(self._capacity, self._tokens + (now - self._updated) * self._rate)
            self._updated = now
            if self._tokens >= 1.0:
                self._tokens -= 1.0
                return 0.0
            return (1.0 - self._tokens) / self._rate


class RateLimit:
    """Waits for a token up to ``max_wait_s``, then refuses rather than queueing forever."""

    def __init__(
        self,
        bucket: TokenBucket,
        *,
        max_wait_s: float,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """Create the layer."""
        self._bucket = bucket
        self._max_wait_s = max_wait_s
        self._sleep = sleep

    def __call__[ResultT: BaseModel](
        self, call: Call[ResultT], proceed: Callable[[], ResultT], /
    ) -> ResultT:
        """Throttle, then proceed."""
        waited = 0.0
        while (wait := self._bucket.try_acquire()) > 0.0:
            if waited + wait > self._max_wait_s:
                raise ExternalRateLimited(call.service, retry_after_s=wait)
            trace.get_current_span().add_event(
                semconv.EVENT_RATE_LIMIT_WAIT, {"wait_s": round(wait, 3)}
            )
            self._sleep(wait)
            waited += wait
        return proceed()


class KeyedRateLimiter:
    """Per-client buckets for inbound traffic.

    The number of tracked clients is bounded, evicting the least recently seen, so a flood
    of distinct client addresses cannot exhaust memory.
    """

    def __init__(
        self,
        *,
        rate_per_s: float,
        burst: int,
        max_keys: int,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Create the limiter."""
        self._rate = rate_per_s
        self._burst = burst
        self._max_keys = max_keys
        self._clock = clock
        self._buckets: OrderedDict[str, TokenBucket] = OrderedDict()
        self._lock = threading.Lock()

    def try_acquire(self, key: str) -> float:
        """Return ``0.0`` if ``key`` may proceed, otherwise the seconds until it may."""
        with self._lock:
            bucket = self._buckets.get(key)
            if bucket is None:
                bucket = TokenBucket(rate_per_s=self._rate, burst=self._burst, clock=self._clock)
                self._buckets[key] = bucket
                if len(self._buckets) > self._max_keys:
                    self._buckets.popitem(last=False)
            else:
                self._buckets.move_to_end(key)
        return bucket.try_acquire()
