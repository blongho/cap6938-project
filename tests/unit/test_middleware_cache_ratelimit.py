# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
import pytest

from nutricart.domain import errors
from nutricart.domain.models import CachePolicy, HealthData
from nutricart.middleware.base import Call, Invoker
from nutricart.middleware.cache import Cache
from nutricart.middleware.ratelimit import KeyedRateLimiter, RateLimit, TokenBucket
from tests.support import FakeClock, MemoryCacheStore

RESULT = HealthData(version="42")


def call(cache_key: str | None = "k1") -> Call[HealthData]:
    return Call(
        service="nutrients",
        operation="search",
        result_type=HealthData,
        idempotent=True,
        cache_key=cache_key,
    )


class Counter:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> HealthData:
        self.calls += 1
        return RESULT


def cached(store: MemoryCacheStore, policy: CachePolicy) -> Invoker:
    return Invoker([Cache(store, policy)])


class TestCache:
    def test_read_write_stores_then_serves(self, memory_store: MemoryCacheStore) -> None:
        upstream = Counter()
        assert cached(memory_store, "read_write")(call(), upstream) == RESULT
        assert cached(memory_store, "read_write")(call(), upstream) == RESULT
        assert upstream.calls == 1
        assert ("nutrients.search", "k1") in memory_store.entries

    def test_read_only_refuses_a_miss_without_calling_upstream(
        self, memory_store: MemoryCacheStore
    ) -> None:
        upstream = Counter()
        with pytest.raises(errors.CacheMiss) as caught:
            cached(memory_store, "read_only")(call(), upstream)
        assert upstream.calls == 0
        assert caught.value.service == "nutrients"

    def test_read_only_serves_hits(self, memory_store: MemoryCacheStore) -> None:
        memory_store.put("nutrients.search", "k1", RESULT.model_dump_json())
        upstream = Counter()
        assert cached(memory_store, "read_only")(call(), upstream) == RESULT
        assert upstream.calls == 0

    @pytest.mark.parametrize(("policy", "key"), [("off", "k1"), ("read_write", None)])
    def test_bypass(
        self, memory_store: MemoryCacheStore, policy: CachePolicy, key: str | None
    ) -> None:
        upstream = Counter()
        cached(memory_store, policy)(call(key), upstream)
        cached(memory_store, policy)(call(key), upstream)
        assert upstream.calls == 2
        assert memory_store.entries == {}

    def test_corrupt_entries_are_misses(self, memory_store: MemoryCacheStore) -> None:
        memory_store.put("nutrients.search", "k1", '{"not": "a health payload"}')
        with pytest.raises(errors.CacheMiss):
            cached(memory_store, "read_only")(call(), Counter())
        upstream = Counter()
        assert cached(memory_store, "read_write")(call(), upstream) == RESULT
        assert upstream.calls == 1
        assert memory_store.get("nutrients.search", "k1") == RESULT.model_dump_json()


class TestTokenBucket:
    def test_allows_a_burst_then_paces(self, clock: FakeClock) -> None:
        bucket = TokenBucket(rate_per_s=2.0, burst=3, clock=clock)
        assert [bucket.try_acquire() for _ in range(3)] == [0.0, 0.0, 0.0]
        assert bucket.try_acquire() == pytest.approx(0.5)
        clock.now += 0.5
        assert bucket.try_acquire() == 0.0

    def test_refill_is_capped_at_the_burst(self, clock: FakeClock) -> None:
        bucket = TokenBucket(rate_per_s=1.0, burst=2, clock=clock)
        clock.now += 3600
        assert [bucket.try_acquire() == 0.0 for _ in range(3)] == [True, True, False]


class TestRateLimit:
    def test_waits_for_a_token(self, clock: FakeClock) -> None:
        bucket = TokenBucket(rate_per_s=1.0, burst=1, clock=clock)
        stack = Invoker([RateLimit(bucket, max_wait_s=5.0, sleep=clock.sleep)])
        upstream = Counter()
        stack(call(), upstream)
        stack(call(), upstream)
        assert upstream.calls == 2
        assert clock.sleeps == [pytest.approx(1.0)]

    def test_refuses_rather_than_waiting_too_long(self, clock: FakeClock) -> None:
        bucket = TokenBucket(rate_per_s=0.1, burst=1, clock=clock)
        stack = Invoker([RateLimit(bucket, max_wait_s=1.0, sleep=clock.sleep)])
        upstream = Counter()
        stack(call(), upstream)
        with pytest.raises(errors.ExternalRateLimited) as caught:
            stack(call(), upstream)
        assert upstream.calls == 1
        assert caught.value.retry_after_s == pytest.approx(10.0)


class TestKeyedRateLimiter:
    def test_clients_are_independent(self, clock: FakeClock) -> None:
        limiter = KeyedRateLimiter(rate_per_s=1.0, burst=1, max_keys=10, clock=clock)
        assert limiter.try_acquire("10.0.0.1") == 0.0
        assert limiter.try_acquire("10.0.0.1") > 0.0
        assert limiter.try_acquire("10.0.0.2") == 0.0

    def test_tracked_clients_are_bounded(self, clock: FakeClock) -> None:
        limiter = KeyedRateLimiter(rate_per_s=1.0, burst=1, max_keys=2, clock=clock)
        for key in ("a", "b", "c"):
            limiter.try_acquire(key)
        assert limiter.try_acquire("c") > 0.0
        assert limiter.try_acquire("a") == 0.0  # evicted, so it starts with a full bucket
