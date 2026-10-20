# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The composed stack: layer order, and one call traced end to end."""

import json
from decimal import Decimal
from pathlib import Path

import pytest

from nutricart.config import Settings
from nutricart.domain import errors
from nutricart.domain.models import LLMResponse, Usage
from nutricart.middleware.base import Call
from nutricart.middleware.cache import Cache
from nutricart.middleware.faults import FaultInjector
from nutricart.middleware.ratelimit import RateLimit
from nutricart.middleware.retry import Retry
from nutricart.middleware.stack import build_invoker
from nutricart.middleware.tracing import Tracing
from nutricart.observability.context import run_scope
from nutricart.observability.redaction import Redactor
from nutricart.observability.tracing import create_tracer_provider
from tests.support import FakeClock, MemoryCacheStore

RESPONSE = LLMResponse(
    text='{"servings": 2}',
    model="test-model",
    usage=Usage(tokens_in=100, tokens_out=20, cost_usd=Decimal("0.00012")),
)
CALL = Call(
    service="llm", operation="complete", result_type=LLMResponse, idempotent=True, cache_key="abc"
)


def with_faults(settings: Settings, **changes: object) -> Settings:
    return settings.model_copy(
        update={"faults": settings.faults.model_copy(update={"enabled": True, **changes})}
    )


def test_layers_follow_the_documented_order(settings: Settings, tmp_path: Path) -> None:
    tracer = create_tracer_provider(tmp_path, Redactor()).get_tracer("t")
    cached = with_faults(settings).model_copy(update={"mode": "cached"})
    invoker = build_invoker(cached, "llm", tracer=tracer, cache_store=MemoryCacheStore())
    assert [type(layer) for layer in invoker.layers] == [
        Tracing,
        Cache,
        RateLimit,
        Retry,
        FaultInjector,
    ]


def test_offline_faults_stand_in_front_of_the_fixtures(settings: Settings) -> None:
    offline = with_faults(settings).model_copy(update={"mode": "offline"})
    invoker = build_invoker(offline, "llm", tracer=None, cache_store=MemoryCacheStore())
    assert [type(layer) for layer in invoker.layers] == [RateLimit, Retry, FaultInjector, Cache]


def test_offline_replay_recovers_from_scripted_faults(settings: Settings, clock: FakeClock) -> None:
    store = MemoryCacheStore()
    store.put("llm.complete", "abc", RESPONSE.model_dump_json())
    offline = with_faults(settings, script=("rate_limit", "malformed")).model_copy(
        update={"mode": "offline"}
    )
    invoker = build_invoker(
        offline, "llm", tracer=None, cache_store=store, sleep=clock.sleep, clock=clock
    )
    with run_scope("run-1"):
        assert invoker(CALL, lambda: pytest.fail("offline never reaches the adapter")) == RESPONSE
    assert len(clock.sleeps) == 2


def test_optional_layers_are_left_out(settings: Settings) -> None:
    untargeted = with_faults(settings, services=frozenset({"commerce"}))
    invoker = build_invoker(untargeted, "llm", tracer=None, cache_store=None)
    assert [type(layer) for layer in invoker.layers] == [RateLimit, Retry]


def test_cache_layer_is_skipped_when_policy_is_off(settings: Settings) -> None:
    off = settings.model_copy(update={"cache": settings.cache.model_copy(update={"policy": "off"})})
    invoker = build_invoker(off, "llm", tracer=None, cache_store=MemoryCacheStore())
    assert Cache not in [type(layer) for layer in invoker.layers]


def test_one_call_traced_through_retry_and_cache(
    settings: Settings, tmp_path: Path, clock: FakeClock
) -> None:
    read_write = settings.model_copy(
        update={"cache": settings.cache.model_copy(update={"policy": "read_write"})}
    )
    provider = create_tracer_provider(tmp_path, Redactor())
    invoker = build_invoker(
        read_write,
        "llm",
        tracer=provider.get_tracer("t"),
        cache_store=MemoryCacheStore(),
        sleep=clock.sleep,
        clock=clock,
    )
    failures = [errors.ExternalUnavailable("llm")]

    def adapter() -> LLMResponse:
        if failures:
            raise failures.pop()
        return RESPONSE

    with run_scope("run-stack"):
        assert invoker(CALL, adapter) == RESPONSE
        assert (
            invoker(CALL, lambda: pytest.fail("a cache hit must not reach the adapter")) == RESPONSE
        )

    first, second = (
        json.loads(line) for line in next(tmp_path.glob("*.jsonl")).read_text().splitlines()
    )
    assert first["step"] == "llm.complete"
    assert first["run_id"] == "run-stack"
    assert first["attempt"] == 2
    assert first["events"][0]["name"] == "retry"
    assert first["events"][0]["attributes"]["error_code"] == "EXTERNAL_UNAVAILABLE"
    assert (first["tokens_in"], first["tokens_out"], first["cost_usd"]) == (100, 20, "0.00012")
    assert first["attributes"]["nutricart.cache.hit"] is False
    assert second["attributes"]["nutricart.cache.hit"] is True
    assert second["attempt"] is None


def test_failures_are_traced_with_their_code(settings: Settings, tmp_path: Path) -> None:
    provider = create_tracer_provider(tmp_path, Redactor())
    invoker = build_invoker(settings, "llm", tracer=provider.get_tracer("t"), cache_store=None)

    def broken() -> LLMResponse:
        raise ValueError("adapter bug")

    with pytest.raises(ValueError, match="adapter bug"):
        invoker(CALL, broken)
    record = json.loads(next(tmp_path.glob("*.jsonl")).read_text())
    assert record["status"] == "error"
    assert record["error_code"] == "INTERNAL_ERROR"
    assert record["attributes"]["error.type"] == "ValueError"
    assert "adapter bug" not in json.dumps(record)
