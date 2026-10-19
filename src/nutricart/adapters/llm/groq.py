# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Groq chat completions (OpenAI-compatible), with strict structured output.

Retry, caching, rate limiting, fault injection and tracing are not here: the middleware
chain wraps this adapter. The adapter only translates one request into one HTTP call and
the answer, or the failure, into the port's types.
"""

import logging
from collections.abc import Mapping
from decimal import Decimal
from typing import Final

import httpx
from pydantic import BaseModel, ConfigDict, Field, JsonValue, SecretStr, ValidationError

from nutricart.adapters.http import build_client
from nutricart.config import Settings, TokenPrice
from nutricart.domain.errors import (
    ConfigError,
    ExternalMalformedResponse,
    ExternalRateLimited,
    ExternalServiceError,
    ExternalTimeout,
    ExternalUnavailable,
)
from nutricart.domain.models import LLMRequest, LLMResponse, Usage

_log = logging.getLogger(__name__)

_SERVICE: Final = "llm"
_PER_MILLION: Final = Decimal(1_000_000)
_SCHEMA_REJECTED: Final = "json_validate_failed"
_CUT_OFF = (
    "The language model's reply was cut off before it finished. "
    "Raise NUTRICART_LLM__MAX_TOKENS and try again."
)
_REFUSED = "The language model provider refused the request."
_NO_KEY = "The configuration is invalid. Each entry in errors names a field or file."


class _Reply(BaseModel):
    """Only the fields NutriCart reads.

    Unknown fields are ignored: the provider adds fields over time, and a new one must not
    break parsing.
    """

    model_config = ConfigDict(extra="ignore", frozen=True)


class _Message(_Reply):
    content: str | None = None


class _Choice(_Reply):
    message: _Message
    finish_reason: str | None = None


class _TokenUsage(_Reply):
    prompt_tokens: int = Field(ge=0)
    completion_tokens: int = Field(ge=0)


class _Completion(_Reply):
    model: str = Field(min_length=1)
    choices: tuple[_Choice, ...] = Field(min_length=1)
    usage: _TokenUsage


class _ErrorBody(_Reply):
    class _Error(_Reply):
        code: str | None = None

    error: _Error | None = None


class GroqProvider:
    """Calls Groq's ``/chat/completions`` endpoint."""

    def __init__(
        self,
        client: httpx.Client,
        *,
        api_key: SecretStr | None,
        prices: Mapping[str, TokenPrice],
    ) -> None:
        """Create the adapter.

        Args:
            client: A client from :func:`nutricart.adapters.http.build_client`.
            api_key: ``None`` in offline mode, where the adapter is never reached; a call
                without a key fails with a configuration error.
            prices: Dollars per million tokens by model id, for the cost metric.
        """
        self._client = client
        self._api_key = api_key
        self._prices = prices

    @property
    def name(self) -> str:
        """Registry name."""
        return "groq"

    def complete(self, request: LLMRequest) -> LLMResponse:
        """Send one request and translate the reply.

        Raises:
            ExternalTimeout: No reply within the timeout.
            ExternalRateLimited: HTTP 429, with the provider's Retry-After when it sent one.
            ExternalUnavailable: HTTP 5xx or a connection failure.
            ExternalMalformedResponse: The reply was not a usable completion, or the
                provider could not produce output matching the schema.
            ExternalServiceError: Any other refusal, including a cut-off reply. Not retried.
            ConfigError: No API key is configured.
        """
        if self._api_key is None:
            raise ConfigError(_NO_KEY, errors={"GROQ_API_KEY": ["Set it to call Groq."]})
        try:
            response = self._client.post(
                "chat/completions",
                json=_body(request),
                headers={"Authorization": f"Bearer {self._api_key.get_secret_value()}"},
            )
        except httpx.TimeoutException as exc:
            raise ExternalTimeout(_SERVICE) from exc
        except httpx.HTTPError as exc:
            raise ExternalUnavailable(_SERVICE) from exc
        _raise_for_status(response)
        try:
            completion = _Completion.model_validate_json(response.content)
        except ValidationError as exc:
            raise ExternalMalformedResponse(_SERVICE) from exc
        choice = completion.choices[0]
        if choice.finish_reason == "length":
            raise ExternalServiceError(_SERVICE, _CUT_OFF)
        if not choice.message.content:
            raise ExternalMalformedResponse(_SERVICE)
        return LLMResponse(
            text=choice.message.content,
            model=completion.model,
            usage=Usage(
                tokens_in=completion.usage.prompt_tokens,
                tokens_out=completion.usage.completion_tokens,
                cost_usd=self._cost(request.model, completion.usage),
            ),
        )

    def _cost(self, model: str, usage: _TokenUsage) -> Decimal:
        price = self._prices.get(model)
        if price is None:
            _log.warning("llm.unpriced_model", extra={"fields": {"model": model}})
            return Decimal(0)
        return (
            Decimal(usage.prompt_tokens) * price.input
            + Decimal(usage.completion_tokens) * price.output
        ) / _PER_MILLION


def create(settings: Settings) -> GroqProvider:
    """Registry factory: build the adapter from settings."""
    client = build_client(
        str(settings.groq.base_url),
        allowed_hosts=settings.http.allowed_hosts,
        timeout_s=settings.llm.timeout_s,
        setting="groq.base_url",
    )
    return GroqProvider(
        client,
        api_key=settings.secret("GROQ_API_KEY"),
        prices=settings.llm.prices_per_million_usd,
    )


def _body(request: LLMRequest) -> dict[str, JsonValue]:
    body: dict[str, JsonValue] = {
        "model": request.model,
        "messages": [message.model_dump() for message in request.messages],
        "temperature": request.temperature,
        "max_completion_tokens": request.max_tokens,
    }
    if request.reasoning_effort is not None:
        body["reasoning_effort"] = request.reasoning_effort
        # The reasoning text is never used, so it is not sent back, recorded or cached.
        body["include_reasoning"] = False
    if request.json_schema is not None:
        name = request.json_schema.get("title")
        body["response_format"] = {
            "type": "json_schema",
            "json_schema": {
                "name": name if isinstance(name, str) else "reply",
                "strict": True,
                "schema": request.json_schema,
            },
        }
    return body


def _raise_for_status(response: httpx.Response) -> None:
    status = response.status_code
    if status < 400:
        return
    _log.warning("llm.http_error", extra={"fields": {"status": status}})
    if status == 429:
        raise ExternalRateLimited(_SERVICE, retry_after_s=_retry_after(response))
    if status >= 500:
        raise ExternalUnavailable(_SERVICE)
    if _error_code(response) == _SCHEMA_REJECTED:
        raise ExternalMalformedResponse(_SERVICE)
    raise ExternalServiceError(_SERVICE, _REFUSED)


def _retry_after(response: httpx.Response) -> float | None:
    try:
        seconds = float(response.headers.get("retry-after", ""))
    except ValueError:
        return None
    return seconds if seconds >= 0 else None


def _error_code(response: httpx.Response) -> str | None:
    try:
        body = _ErrorBody.model_validate_json(response.content)
    except ValidationError:
        return None
    return body.error.code if body.error is not None else None
