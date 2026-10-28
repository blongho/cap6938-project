# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Committed fixtures: their store, the cache tiers, and the live-mode fallback."""

import json
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import BaseModel

from nutricart.config import Settings
from nutricart.domain import errors
from nutricart.domain.models import LLMMessage, LLMRequest, LLMResponse, Usage
from nutricart.middleware.base import Call, Invoker
from nutricart.middleware.cache import Cache, FixtureStore, SqliteCacheStore, TieredStore
from nutricart.middleware.fallback import FixtureFallback
from nutricart.middleware.faults import FaultInjector
from nutricart.middleware.llm import ManagedLLM, request_key
from nutricart.middleware.ratelimit import RateLimit
from nutricart.middleware.retry import Retry
from nutricart.middleware.stack import build_cache_store, build_invoker
from nutricart.middleware.tracing import Tracing
from nutricart.observability.context import attempt_scope
from nutricart.observability.redaction import Redactor
from nutricart.observability.tracing import create_tracer_provider
from tests.support import MemoryCacheStore, ScriptedLLM

RESPONSE = LLMResponse(
    text='{"servings": 2}',
    model="m",
    usage=Usage(tokens_in=1, tokens_out=1, cost_usd=Decimal("0.000001")),
)
KEY = "a" * 64
CALL = Call(
    service="llm", operation="complete", result_type=LLMResponse, idempotent=True, cache_key=KEY
)
REQUEST = LLMRequest(
    model="m",
    messages=(LLMMessage(role="user", content="hi"),),
    max_tokens=10,
    prompt_hash="0" * 64,
)


def in_mode(settings: Settings, mode: str, **cache: object) -> Settings:
    policy = {"offline": "read_only", "cached": "read_write", "live": "off"}[mode]
    return settings.model_copy(
        update={
            "mode": mode,
            "cache": settings.cache.model_copy(update={"policy": policy, **cache}),
        }
    )


def failing(error: Exception) -> LLMResponse:
    raise error


class TestFixtureStore:
    def test_round_trip_writes_one_reviewable_file(self, tmp_path: Path) -> None:
        store = FixtureStore(tmp_path)
        store.put("llm.complete", KEY, RESPONSE.model_dump_json())
        path = tmp_path / "llm.complete" / f"{KEY}.json"
        entry = json.loads(path.read_text(encoding="utf-8"))
        assert set(entry) == {"namespace", "request_sha256", "recorded_at", "response"}
        assert entry["response"]["text"] == RESPONSE.text
        stored = store.get("llm.complete", KEY)
        assert stored is not None
        assert LLMResponse.model_validate_json(stored) == RESPONSE

    def test_a_missing_fixture_is_a_miss(self, tmp_path: Path) -> None:
        assert FixtureStore(tmp_path / "absent").get("llm.complete", KEY) is None

    @pytest.mark.parametrize(
        ("namespace", "key"),
        [("../etc", KEY), ("llm.complete", "../../secrets"), ("llm/complete", KEY), ("llm", "")],
    )
    def test_unsafe_names_never_become_paths(
        self, tmp_path: Path, namespace: str, key: str
    ) -> None:
        with pytest.raises(ValueError, match="unsafe"):
            FixtureStore(tmp_path).get(namespace, key)


def test_tiers_read_in_order_and_write_to_one() -> None:
    first, second, writer = MemoryCacheStore(), MemoryCacheStore(), MemoryCacheStore()
    second.put("n", "k", "from-second")
    store = TieredStore(readers=(first, second), writer=writer)
    assert store.get("n", "k") == "from-second"
    first.put("n", "k", "from-first")
    assert store.get("n", "k") == "from-first"
    store.put("n", "new", "v")
    assert writer.entries == {("n", "new"): "v"}
    assert ("n", "new") not in first.entries


def test_offline_reads_only_the_fixtures(settings: Settings) -> None:
    assert isinstance(build_cache_store(in_mode(settings, "offline")), FixtureStore)


@pytest.mark.parametrize(("record", "target"), [(False, SqliteCacheStore), (True, FixtureStore)])
def test_cached_mode_writes_locally_unless_recording(
    settings: Settings, record: bool, target: type
) -> None:
    store = build_cache_store(in_mode(settings, "cached", record_fixtures=record))
    assert isinstance(store, TieredStore)
    assert isinstance(store._writer, target)


class TestFallback:
    def test_a_retryable_failure_is_answered_from_the_fixtures(self, tmp_path: Path) -> None:
        fixtures = MemoryCacheStore()
        fixtures.put(CALL.namespace, KEY, RESPONSE.model_dump_json())
        provider = create_tracer_provider(tmp_path, Redactor())
        invoker = Invoker([Tracing(provider.get_tracer("t")), FixtureFallback(fixtures)])
        assert invoker(CALL, lambda: failing(errors.ExternalUnavailable("llm"))) == RESPONSE
        trace_file = next(tmp_path.glob("*.jsonl"))
        [span] = [json.loads(line) for line in trace_file.read_text(encoding="utf-8").splitlines()]
        assert span["attributes"]["nutricart.fallback"] is True
        assert span["events"][0]["name"] == "fallback.fixture"

    @pytest.mark.parametrize(
        "error",
        [errors.ExternalServiceError("llm", "refused"), errors.ConfigError("bad")],
    )
    def test_refusals_are_never_hidden(self, error: Exception) -> None:
        fixtures = MemoryCacheStore()
        fixtures.put(CALL.namespace, KEY, RESPONSE.model_dump_json())
        with pytest.raises(type(error)):
            FixtureFallback(fixtures)(CALL, lambda: failing(error))

    def test_without_a_fixture_the_original_error_surfaces(self) -> None:
        with pytest.raises(errors.ExternalTimeout):
            FixtureFallback(MemoryCacheStore())(
                CALL, lambda: failing(errors.ExternalTimeout("llm"))
            )

    def test_an_unreadable_fixture_does_not_mask_the_failure(self) -> None:
        fixtures = MemoryCacheStore()
        fixtures.put(CALL.namespace, KEY, '{"not": "a response"}')
        with pytest.raises(errors.ExternalTimeout):
            FixtureFallback(fixtures)(CALL, lambda: failing(errors.ExternalTimeout("llm")))


def test_the_fallback_sits_between_cache_and_rate_limit(settings: Settings, tmp_path: Path) -> None:
    cached = in_mode(settings, "cached")
    cached = cached.model_copy(
        update={"faults": cached.faults.model_copy(update={"enabled": True})}
    )
    tracer = create_tracer_provider(tmp_path, Redactor()).get_tracer("t")
    invoker = build_invoker(
        cached,
        "llm",
        tracer=tracer,
        cache_store=MemoryCacheStore(),
        fallback_store=MemoryCacheStore(),
    )
    assert [type(layer) for layer in invoker.layers] == [
        Tracing,
        Cache,
        FixtureFallback,
        RateLimit,
        Retry,
        FaultInjector,
    ]


@pytest.mark.parametrize(("mode", "enabled"), [("offline", True), ("live", False)])
def test_the_fallback_is_left_out_offline_or_when_disabled(
    settings: Settings, mode: str, enabled: bool
) -> None:
    chosen = in_mode(settings, mode, fixture_fallback=enabled)
    invoker = build_invoker(
        chosen, "llm", tracer=None, cache_store=None, fallback_store=MemoryCacheStore()
    )
    assert FixtureFallback not in [type(layer) for layer in invoker.layers]


def test_request_keys_change_with_anything_that_shapes_the_reply() -> None:
    base = request_key("groq", REQUEST)
    assert base == request_key("groq", REQUEST)
    assert len(base) == 64
    assert base != request_key("ollama", REQUEST)
    assert base != request_key("groq", REQUEST.model_copy(update={"model": "other"}))
    assert base != request_key("groq", REQUEST.model_copy(update={"reasoning_effort": "high"}))


def test_a_later_attempt_has_its_own_key_and_the_first_keeps_the_old_one() -> None:
    base = request_key("groq", REQUEST)
    assert request_key("groq", REQUEST, attempt=1) == base
    assert request_key("groq", REQUEST, attempt=2) not in {
        base,
        request_key("groq", REQUEST, attempt=3),
    }
    seen: list[str | None] = []

    class Recorder:
        def __call__[ResultT: BaseModel](
            self, call: Call[ResultT], proceed: Callable[[], ResultT], /
        ) -> ResultT:
            seen.append(call.cache_key)
            return proceed()

    llm = ManagedLLM(ScriptedLLM("{}", "{}", name="groq"), Invoker([Recorder()]))
    llm.complete(REQUEST)
    with attempt_scope(2):
        llm.complete(REQUEST)
    assert seen == [base, request_key("groq", REQUEST, attempt=2)]


def test_managed_calls_carry_the_key_and_span_attributes() -> None:
    seen: list[Call[LLMResponse]] = []

    class Recorder:
        def __call__[ResultT: BaseModel](
            self, call: Call[ResultT], proceed: Callable[[], ResultT], /
        ) -> ResultT:
            seen.append(call)  # type: ignore[arg-type]  # only LLM calls pass through here
            return proceed()

    llm = ManagedLLM(ScriptedLLM("{}", name="groq"), Invoker([Recorder()]))
    assert llm.name == "groq"
    assert llm.complete(REQUEST).text == "{}"
    [call] = seen
    assert call.cache_key == request_key("groq", REQUEST)
    assert call.idempotent
    assert call.attributes == {
        "gen_ai.request.model": "m",
        "nutricart.prompt.hash": "0" * 64,
    }
