# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Test doubles shared across suites."""

import json
from decimal import Decimal

from nutricart.domain.models import LLMRequest, LLMResponse, Usage

VALID_EXTRACTION: dict[str, object] = {
    "servings": 2,
    "kcal_per_day": 2000,
    "diets": ["vegetarian"],
    "allergies": ["dairy"],
    "avoid": ["mushrooms"],
    "meals": {"breakfast": None, "lunch": None, "dinner": 5, "snack": None},
    "macros": None,
}


def extraction_json(**changes: object) -> str:
    """A valid model reply, with some fields changed."""
    return json.dumps(VALID_EXTRACTION | changes)


class FakeClock:
    """Monotonic time that only moves when a test (or an injected sleep) moves it."""

    def __init__(self, start: float = 1_000.0) -> None:
        self.now = start
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class MemoryCacheStore:
    """A dict-backed cache store for middleware tests."""

    def __init__(self) -> None:
        self.entries: dict[tuple[str, str], str] = {}

    def get(self, namespace: str, key: str) -> str | None:
        return self.entries.get((namespace, key))

    def put(self, namespace: str, key: str, value: str) -> None:
        self.entries[(namespace, key)] = value


class ScriptedLLM:
    """An LLM double that answers from a script and records every request.

    Each scripted item is either reply text or an exception to raise. ``name`` can be set to
    a real provider's, so recorded fixtures keyed by that provider are found.
    """

    def __init__(self, *script: str | Exception, name: str = "scripted") -> None:
        self.script = list(script)
        self.requests: list[LLMRequest] = []
        self.name = name

    def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        if not self.script:
            raise AssertionError("ScriptedLLM was called more often than scripted")
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return LLMResponse(
            text=item,
            model=request.model,
            usage=Usage(tokens_in=100, tokens_out=20, cost_usd=Decimal("0.00001")),
        )
