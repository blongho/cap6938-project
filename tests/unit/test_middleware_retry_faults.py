# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
from collections.abc import Callable

import pytest

from nutricart.config import FaultPolicy, RetryPolicy
from nutricart.determinism import derive_rng
from nutricart.domain import errors
from nutricart.domain.models import FaultKind, HealthData
from nutricart.middleware.base import Call, Invoker
from nutricart.middleware.faults import FaultInjector
from nutricart.middleware.retry import Retry
from nutricart.observability.context import run_scope
from tests.support import FakeClock

POLICY = RetryPolicy(max_attempts=3, base_delay_s=0.5, max_delay_s=8.0)
RESULT = HealthData(version="1")


def call(*, idempotent: bool = True) -> Call[HealthData]:
    return Call(service="llm", operation="complete", result_type=HealthData, idempotent=idempotent)


def flaky(failures: list[Exception]) -> tuple[Callable[[], HealthData], list[int]]:
    calls: list[int] = []

    def fn() -> HealthData:
        calls.append(1)
        if failures:
            raise failures.pop(0)
        return RESULT

    return fn, calls


def retry(clock: FakeClock, policy: RetryPolicy = POLICY) -> Retry:
    return Retry(policy, rng=derive_rng(1, "test"), sleep=clock.sleep)


class TestRetry:
    def test_recovers_from_transient_failures(self, clock: FakeClock) -> None:
        fn, calls = flaky([errors.ExternalTimeout("llm"), errors.ExternalUnavailable("llm")])
        assert Invoker([retry(clock)])(call(), fn) == RESULT
        assert len(calls) == 3
        assert len(clock.sleeps) == 2

    def test_attempts_are_bounded(self, clock: FakeClock) -> None:
        fn, calls = flaky([errors.ExternalTimeout("llm")] * 5)
        with pytest.raises(errors.ExternalTimeout):
            Invoker([retry(clock)])(call(), fn)
        assert len(calls) == POLICY.max_attempts

    def test_non_idempotent_calls_are_never_retried(self, clock: FakeClock) -> None:
        fn, calls = flaky([errors.ExternalUnavailable("commerce")])
        with pytest.raises(errors.ExternalUnavailable):
            Invoker([retry(clock)])(call(idempotent=False), fn)
        assert len(calls) == 1

    @pytest.mark.parametrize(
        "failure", [errors.CacheMiss("nutrients"), errors.ParseError(), ValueError("bug")]
    )
    def test_permanent_failures_pass_straight_through(
        self, clock: FakeClock, failure: Exception
    ) -> None:
        fn, calls = flaky([failure])
        with pytest.raises(type(failure)):
            Invoker([retry(clock)])(call(), fn)
        assert len(calls) == 1
        assert clock.sleeps == []

    @pytest.mark.parametrize("attempt", [1, 2, 3, 4, 5, 6])
    def test_backoff_is_exponential_and_capped(self, clock: FakeClock, attempt: int) -> None:
        ceiling = min(POLICY.max_delay_s, POLICY.base_delay_s * 2 ** (attempt - 1))
        delays = [retry(clock).delay_for(attempt, errors.ExternalTimeout("llm")) for _ in range(50)]
        assert all(0.0 <= delay <= ceiling for delay in delays)

    def test_retry_after_is_honoured_up_to_the_ceiling(self, clock: FakeClock) -> None:
        layer = retry(clock)
        assert layer.delay_for(1, errors.ExternalRateLimited("llm", retry_after_s=2.0)) >= 2.0
        capped = layer.delay_for(1, errors.ExternalRateLimited("llm", retry_after_s=60.0))
        assert capped == POLICY.max_delay_s

    def test_jitter_is_reproducible(self) -> None:
        first, second = FakeClock(), FakeClock()
        for clock in (first, second):
            fn, _ = flaky([errors.ExternalTimeout("llm"), errors.ExternalTimeout("llm")])
            Invoker([retry(clock)])(call(), fn)
        assert first.sleeps == second.sleeps


def faults(*script: FaultKind, **probabilities: float) -> FaultInjector:
    policy = FaultPolicy(
        enabled=True,
        services=frozenset({"llm"}),
        script=script,
        p_timeout=probabilities.get("p_timeout", 0.0),
        p_rate_limit=probabilities.get("p_rate_limit", 0.0),
        p_server_error=probabilities.get("p_server_error", 0.0),
        p_malformed=probabilities.get("p_malformed", 0.0),
        retry_after_s=1.5,
    )
    return FaultInjector(policy, rng=derive_rng(7, "faults.llm"))


class TestFaultInjector:
    @pytest.mark.parametrize(
        ("probability", "expected"),
        [
            ("p_timeout", errors.ExternalTimeout),
            ("p_rate_limit", errors.ExternalRateLimited),
            ("p_server_error", errors.ExternalUnavailable),
            ("p_malformed", errors.ExternalMalformedResponse),
        ],
    )
    def test_each_fault_kind(self, probability: str, expected: type[Exception]) -> None:
        with pytest.raises(expected):
            Invoker([faults(**{probability: 1.0})])(call(), lambda: RESULT)

    def test_rate_limit_faults_carry_retry_after(self) -> None:
        with pytest.raises(errors.ExternalRateLimited) as caught:
            Invoker([faults(p_rate_limit=1.0)])(call(), lambda: RESULT)
        assert caught.value.retry_after_s == 1.5

    def test_zero_probability_never_fires(self) -> None:
        injector = faults()
        assert all(injector.draw("llm") is None for _ in range(200))

    def test_untargeted_services_are_untouched(self) -> None:
        nutrients = Call(
            service="nutrients", operation="search", result_type=HealthData, idempotent=True
        )
        assert Invoker([faults(p_timeout=1.0)])(nutrients, lambda: RESULT) == RESULT

    def test_sequence_is_reproducible_and_near_its_rate(self) -> None:
        def sequence() -> list[bool]:
            injector = faults(p_timeout=0.3)
            return [injector.draw("llm") is not None for _ in range(1000)]

        assert sequence() == sequence()
        assert 0.25 < sum(sequence()) / 1000 < 0.35

    def test_retry_recovers_from_injected_faults(self, clock: FakeClock) -> None:
        recovered = 0
        stack = Invoker([retry(clock), faults(p_server_error=0.4)])
        for _ in range(100):
            try:
                stack(call(), lambda: RESULT)
                recovered += 1
            except errors.ExternalUnavailable:
                pass
        # Three attempts at 40% failure each leave about 6% of calls failing.
        assert 85 <= recovered < 100

    def test_the_script_comes_first_in_order(self) -> None:
        injector = faults("rate_limit", "malformed", p_timeout=1.0)
        with run_scope("run-1"):
            drawn = [type(injector.draw("llm")) for _ in range(3)]
        assert drawn == [
            errors.ExternalRateLimited,
            errors.ExternalMalformedResponse,
            errors.ExternalTimeout,
        ]

    def test_the_script_restarts_with_every_run(self) -> None:
        injector = faults("server_error")
        for run in ("run-1", "run-2"):
            with run_scope(run):
                assert isinstance(injector.draw("llm"), errors.ExternalUnavailable)
                assert injector.draw("llm") is None

    def test_retry_recovers_from_the_whole_script(self, clock: FakeClock) -> None:
        fn, calls = flaky([])
        stack = Invoker([retry(clock), faults("rate_limit", "malformed")])
        with run_scope("run-1"):
            assert stack(call(), fn) == RESULT
        assert len(calls) == 1
        assert clock.sleeps[0] >= 1.5
