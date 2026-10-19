# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The Groq adapter translates one request to one call, and every failure to a typed error."""

import json
from collections.abc import Callable
from decimal import Decimal

import httpx
import pytest
from pydantic import SecretStr

from nutricart.adapters.http import build_client
from nutricart.adapters.llm.groq import GroqProvider
from nutricart.config import Settings
from nutricart.domain import errors
from nutricart.domain.llm_schema import strict_json_schema
from nutricart.domain.models import IntakeExtraction, LLMMessage, LLMRequest
from nutricart.registry import create_llm_provider, llm_provider_names

FAKE_KEY = "gsk_test_value_not_a_real_key_0001"
BASE_URL = "https://api.groq.com/openai/v1"
REQUEST = LLMRequest(
    model="openai/gpt-oss-20b",
    messages=(
        LLMMessage(role="system", content="Extract."),
        LLMMessage(role="user", content="<intake_note>\nA note\n</intake_note>"),
    ),
    max_tokens=1024,
    reasoning_effort="low",
    json_schema=strict_json_schema(IntakeExtraction),
    prompt_hash="0" * 64,
)
Handler = Callable[[httpx.Request], httpx.Response]


def completion(
    content: str | None = '{"ok": true}', finish_reason: str = "stop"
) -> dict[str, object]:
    return {
        "id": "chatcmpl-test",
        "model": "openai/gpt-oss-20b",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": finish_reason,
            }
        ],
        "usage": {"prompt_tokens": 925, "completion_tokens": 139, "total_tokens": 1064},
        "x_groq": {"id": "req_test"},
    }


def provider(settings: Settings, handler: Handler, *, key: str | None = FAKE_KEY) -> GroqProvider:
    client = build_client(
        BASE_URL,
        allowed_hosts=settings.http.allowed_hosts,
        timeout_s=1.0,
        setting="groq.base_url",
        transport=httpx.MockTransport(handler),
    )
    return GroqProvider(
        client,
        api_key=SecretStr(key) if key else None,
        prices=settings.llm.prices_per_million_usd,
    )


def test_a_completion_maps_text_usage_and_cost(settings: Settings) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=completion())

    response = provider(settings, handler).complete(REQUEST)
    assert response.text == '{"ok": true}'
    assert response.model == "openai/gpt-oss-20b"
    assert response.usage.tokens_in == 925
    assert response.usage.tokens_out == 139
    assert response.usage.cost_usd == Decimal("0.000111075")

    [sent] = seen
    assert sent.url == f"{BASE_URL}/chat/completions"
    assert sent.headers["Authorization"] == f"Bearer {FAKE_KEY}"
    body = json.loads(sent.content)
    assert body["model"] == REQUEST.model
    assert body["temperature"] == 0.0
    assert body["max_completion_tokens"] == 1024
    assert body["reasoning_effort"] == "low"
    assert body["include_reasoning"] is False
    assert body["messages"][1]["role"] == "user"
    response_format = body["response_format"]
    assert response_format["type"] == "json_schema"
    assert response_format["json_schema"]["strict"] is True
    assert response_format["json_schema"]["name"] == "IntakeExtraction"


@pytest.mark.parametrize(
    ("status", "headers", "body", "error", "retryable"),
    [
        (429, {"retry-after": "7"}, {}, errors.ExternalRateLimited, True),
        (503, {}, {}, errors.ExternalUnavailable, True),
        (500, {}, {}, errors.ExternalUnavailable, True),
        (
            400,
            {},
            {"error": {"code": "json_validate_failed"}},
            errors.ExternalMalformedResponse,
            True,
        ),
        (400, {}, {"error": {"code": "invalid_request_error"}}, errors.ExternalServiceError, False),
        (401, {}, {"error": {"code": "invalid_api_key"}}, errors.ExternalServiceError, False),
    ],
)
def test_http_failures_become_typed_errors(
    settings: Settings,
    status: int,
    headers: dict[str, str],
    body: dict[str, object],
    error: type[errors.ExternalServiceError],
    retryable: bool,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, headers=headers, json=body)

    with pytest.raises(error) as caught:
        provider(settings, handler).complete(REQUEST)
    assert type(caught.value) is error
    assert caught.value.retryable is retryable
    assert caught.value.service == "llm"
    assert FAKE_KEY not in caught.value.message
    if status == 429:
        assert caught.value.retry_after_s == 7.0


def test_a_missing_retry_after_leaves_the_delay_to_backoff(settings: Settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"retry-after": "soon"})

    with pytest.raises(errors.ExternalRateLimited) as caught:
        provider(settings, handler).complete(REQUEST)
    assert caught.value.retry_after_s is None


@pytest.mark.parametrize(
    ("raised", "error"),
    [
        (httpx.ReadTimeout("slow"), errors.ExternalTimeout),
        (httpx.ConnectError("down"), errors.ExternalUnavailable),
    ],
)
def test_transport_failures_become_typed_errors(
    settings: Settings, raised: Exception, error: type[Exception]
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise raised

    with pytest.raises(error):
        provider(settings, handler).complete(REQUEST)


@pytest.mark.parametrize(
    "payload",
    [
        b"not json",
        json.dumps({"choices": []}).encode(),
        json.dumps(completion(content=None)).encode(),
    ],
)
def test_unusable_replies_are_malformed(settings: Settings, payload: bytes) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=payload)

    with pytest.raises(errors.ExternalMalformedResponse):
        provider(settings, handler).complete(REQUEST)


def test_a_cut_off_reply_is_not_retried(settings: Settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=completion(finish_reason="length"))

    with pytest.raises(errors.ExternalServiceError) as caught:
        provider(settings, handler).complete(REQUEST)
    assert not caught.value.retryable
    assert "NUTRICART_LLM__MAX_TOKENS" in caught.value.message


def test_redirects_are_never_followed(settings: Settings) -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(307, headers={"location": "https://evil.example/steal"})

    with pytest.raises(errors.ExternalMalformedResponse):
        provider(settings, handler).complete(REQUEST)
    assert seen == [f"{BASE_URL}/chat/completions"]


def test_no_key_fails_without_any_request(settings: Settings) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    with pytest.raises(errors.ConfigError) as caught:
        provider(settings, handler, key=None).complete(REQUEST)
    assert "GROQ_API_KEY" in caught.value.errors
    assert seen == []


def test_an_unpriced_model_costs_zero_rather_than_failing(settings: Settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=completion())

    unpriced = REQUEST.model_copy(update={"model": "some/new-model"})
    assert provider(settings, handler).complete(unpriced).usage.cost_usd == 0


@pytest.mark.parametrize(
    "url",
    [
        "http://api.groq.com/openai/v1",
        "https://evil.example/v1",
        "https://api.groq.com.evil.example",
    ],
)
def test_clients_only_reach_allowlisted_https_hosts(settings: Settings, url: str) -> None:
    with pytest.raises(errors.ConfigError) as caught:
        build_client(url, allowed_hosts=settings.http.allowed_hosts, timeout_s=1.0, setting="x")
    assert "x" in caught.value.errors


def test_the_registry_builds_the_configured_provider(settings: Settings) -> None:
    assert "groq" in llm_provider_names()
    assert create_llm_provider(settings).name == "groq"


def test_an_unknown_provider_names_the_installed_ones(settings: Settings) -> None:
    other = settings.model_copy(
        update={"llm": settings.llm.model_copy(update={"provider": "nope"})}
    )
    with pytest.raises(errors.ConfigError) as caught:
        create_llm_provider(other)
    assert "groq" in str(caught.value.errors["llm.provider"])
