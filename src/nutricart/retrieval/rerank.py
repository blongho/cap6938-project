# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Reranking the safe candidates of one meal slot for one client.

The reranker sees only recipes the knowledge-graph filter passed, and it never adds one, so
ranking can make a week more pleasing but never less safe. A candidate's score is the
weighted mean of four signals, each in [0, 1]:

* **dense**: cosine similarity to the slot's query, rescaled across the candidates;
* **cross-encoder**: how relevant a cross-encoder judged the recipe to the slot's diet query
  or, when the client has preferences, to each preference query, averaged and rescaled. The
  scores are computed when the index is built, so planning runs no model;
* **nutrient fit**: how close one serving is to the meal's energy target, judged on the log of
  the portion it would need, and to the macronutrient split when the client has one;
* **preference**: the share of the client's preferences the recipe is tagged with, where
  matching two preferences already counts in full.

Ties are broken by recipe id, so the same inputs always rank the same way.
"""

import math
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Final

import numpy as np
from numpy.typing import NDArray

from nutricart.config import Settings
from nutricart.domain.models import (
    ClientProfile,
    NutrientTotals,
    RankedRecipe,
    Recipe,
    RetrievalQuery,
    ScoredRecipe,
)
from nutricart.nutrition.shares import energy_shares
from nutricart.retrieval.index import RecipeIndex

_DIGITS: Final = 6
_KCAL_PER_G: Final = {"protein_g": 4.0, "fat_g": 9.0, "carb_g": 4.0}
# A recipe tagged with this many of the client's preferences matches them in full.
_FULL_PREFERENCE_MATCH: Final = 2


class ProfileReranker:
    """Implements the ``Reranker`` port with precomputed cross-encoder scores."""

    def __init__(
        self,
        index: RecipeIndex,
        recipes: Mapping[str, Recipe],
        per_serving: Mapping[str, NutrientTotals],
        settings: Settings,
    ) -> None:
        """Create the reranker.

        Args:
            index: The loaded index, with its cross-encoder scores when it has them.
            recipes: Every recipe in the library, by id.
            per_serving: Energy and macronutrients of one serving of each recipe.
            settings: Rerank weights, energy shares and portion bounds.
        """
        self._index = index
        self._rows = index.rows
        self._recipes = recipes
        self._per_serving = per_serving
        self._settings = settings
        rerank = settings.rerank
        self._weights = (
            rerank.dense_weight,
            rerank.cross_encoder_weight,
            rerank.nutrient_fit_weight,
            rerank.preference_weight,
        )

    def ranked(
        self,
        query: RetrievalQuery,
        candidates: Sequence[ScoredRecipe],
        profile: ClientProfile,
    ) -> tuple[RankedRecipe, ...]:
        """Every candidate with its new score and the signals behind it, best first."""
        if not candidates:
            return ()
        dense = _rescaled(np.asarray([item.score for item in candidates], dtype=np.float64))
        cross = _rescaled(self._cross_encoder(query, candidates))
        total = sum(self._weights)
        rows: list[RankedRecipe] = []
        for position, item in enumerate(candidates):
            recipe = self._recipes[item.recipe_id]
            matched = frozenset(profile.preferences & recipe.tags)
            signals = (
                round(float(dense[position]), _DIGITS),
                round(float(cross[position]), _DIGITS),
                round(self._nutrient_fit(recipe.id, query, profile), _DIGITS),
                round(_preference(len(matched), len(profile.preferences)), _DIGITS),
            )
            weighted = sum(w * value for w, value in zip(self._weights, signals, strict=True))
            rows.append(
                RankedRecipe(
                    recipe_id=item.recipe_id,
                    score=round(weighted / total, _DIGITS),
                    dense=signals[0],
                    cross_encoder=signals[1],
                    nutrient_fit=signals[2],
                    preference=signals[3],
                    matched=matched,
                )
            )
        return tuple(sorted(rows, key=lambda row: (-row.score, row.recipe_id)))

    def _cross_encoder(
        self, query: RetrievalQuery, candidates: Sequence[ScoredRecipe]
    ) -> NDArray[np.float64]:
        texts = query.preference_texts or (query.text,)
        tables = [self._index.relevance[text] for text in texts if text in self._index.relevance]
        if not tables:
            return np.zeros(len(candidates))
        rows = [self._rows[item.recipe_id] for item in candidates]
        return np.mean([table[rows] for table in tables], axis=0).astype(np.float64)

    def _nutrient_fit(self, recipe_id: str, query: RetrievalQuery, profile: ClientProfile) -> float:
        nutrients = self._per_serving[recipe_id]
        kcal = float(nutrients.kcal)
        if kcal <= 0:
            return 0.0
        planning = self._settings.planning
        share = float(energy_shares(profile, self._settings.nutrition)[query.slot])
        needed = profile.kcal_per_day * share / kcal
        largest = planning.largest_scale(whole_day=profile.meals_cover_day)
        bound = largest if needed >= 1 else 1 / planning.scale_min
        energy = max(0.0, 1 - abs(math.log(needed)) / math.log(bound))
        if profile.macro_targets is None:
            return energy
        targets = {
            "protein_g": profile.macro_targets.protein_pct,
            "fat_g": profile.macro_targets.fat_pct,
            "carb_g": profile.macro_targets.carb_pct,
        }
        fits = [
            max(0.0, 1 - abs(_share(nutrients, name) - pct / 100) / (pct / 100)) if pct else 1.0
            for name, pct in targets.items()
        ]
        return (energy + sum(fits) / len(fits)) / 2


def _share(nutrients: NutrientTotals, name: str) -> float:
    grams: Decimal = getattr(nutrients, name)
    return float(grams) * _KCAL_PER_G[name] / float(nutrients.kcal)


def _preference(matched: int, wanted: int) -> float:
    if not wanted:
        return 0.0
    return min(1.0, matched / min(wanted, _FULL_PREFERENCE_MATCH))


def _rescaled(values: NDArray[np.float64]) -> NDArray[np.float64]:
    """Min-max scaling, so signals on different scales can be weighed together."""
    low, high = float(values.min()), float(values.max())
    if high - low <= 0:
        return np.ones_like(values) if high > 0 else np.zeros_like(values)
    return (values - low) / (high - low)
