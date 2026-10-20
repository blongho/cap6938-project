# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Test doubles shared across suites."""

import hashlib
import json
from collections.abc import Sequence
from decimal import Decimal

import numpy as np
from numpy.typing import NDArray

from nutricart.domain.models import (
    FdcDataType,
    FoodCandidate,
    FoodNutrients,
    FoodPortion,
    FoodSearchResult,
    LLMRequest,
    LLMResponse,
    NutrientTotals,
    Usage,
)

VALID_EXTRACTION: dict[str, object] = {
    "servings": 2,
    "kcal_per_day": 2000,
    "diets": ["vegetarian"],
    "allergies": ["dairy"],
    "avoid": ["mushrooms"],
    "likes": [],
    "meals": {"breakfast": None, "lunch": None, "dinner": 5, "snack": None},
    "meals_per_day": None,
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


class ScriptedNutrients:
    """A nutrient-source double that answers from dictionaries and records every call."""

    def __init__(
        self,
        searches: dict[str, FoodSearchResult] | None = None,
        foods: dict[int, FoodNutrients] | None = None,
        *,
        name: str = "scripted",
    ) -> None:
        self.searches = searches or {}
        self.foods = foods or {}
        self.name = name
        self.calls: list[tuple[str, object]] = []

    def search(
        self, query: str, *, limit: int, data_types: Sequence[FdcDataType]
    ) -> FoodSearchResult:
        self.calls.append(("search", query))
        return self.searches.get(query, FoodSearchResult(query=query))

    def nutrients(self, fdc_id: int) -> FoodNutrients:
        self.calls.append(("nutrients", fdc_id))
        return self.foods[fdc_id]


def per_100g(kcal: str, protein: str = "0", fat: str = "0", carb: str = "0") -> NutrientTotals:
    """Nutrients per 100 g from short strings."""
    return NutrientTotals(
        kcal=Decimal(kcal), protein_g=Decimal(protein), fat_g=Decimal(fat), carb_g=Decimal(carb)
    )


def food(
    fdc_id: int,
    description: str,
    *portions: tuple[str, str],
    nutrients: NutrientTotals | None = None,
    data_type: FdcDataType = "SR Legacy",
) -> FoodNutrients:
    """A food with portions given as (name, grams) for one of each."""
    return FoodNutrients(
        fdc_id=fdc_id,
        description=description,
        data_type=data_type,
        per_100g=nutrients if nutrients is not None else per_100g("100", "10", "5", "10"),
        portions=tuple(
            FoodPortion(amount=Decimal(1), unit=unit, gram_weight=Decimal(grams))
            for unit, grams in portions
        ),
    )


def hits(query: str, *items: tuple[int, str] | tuple[int, str, FdcDataType]) -> FoodSearchResult:
    """A search result from (fdc_id, description[, data type]) tuples."""
    return FoodSearchResult(
        query=query,
        candidates=tuple(
            FoodCandidate(
                fdc_id=item[0],
                description=item[1],
                data_type=item[2] if len(item) == 3 else "SR Legacy",
            )
            for item in items
        ),
    )


class HashingEmbedder:
    """A deterministic embedder: each word adds weight to a few hashed dimensions."""

    def __init__(self, dimension: int = 32, name: str = "hashing-test") -> None:
        self.dimension = dimension
        self.name = name
        self.calls: list[list[str]] = []

    def embed(self, texts: Sequence[str]) -> NDArray[np.float32]:
        self.calls.append(list(texts))
        rows = np.zeros((len(texts), self.dimension), dtype=np.float32)
        for row, text in enumerate(texts):
            for word in text.lower().replace(".", " ").replace(",", " ").split():
                digest = hashlib.sha256(word.encode()).digest()
                rows[row, digest[0] % self.dimension] += 1.0
                rows[row, digest[1] % self.dimension] += 0.5
        norms = np.linalg.norm(rows, axis=1, keepdims=True)
        return (rows / np.where(norms == 0, 1, norms)).astype(np.float32)


class OverlapScorer:
    """A deterministic cross-encoder double: the logit is the count of shared words."""

    def __init__(self, name: str = "overlap-test") -> None:
        self.name = name
        self.calls: list[str] = []

    def score(self, query: str, documents: Sequence[str]) -> NDArray[np.float32]:
        self.calls.append(query)
        words = set(query.lower().replace(".", " ").replace(",", " ").split())
        return np.asarray(
            [
                len(words & set(doc.lower().replace(".", " ").replace(",", " ").split()))
                for doc in documents
            ],
            dtype=np.float32,
        )
