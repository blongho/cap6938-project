# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Dense retrieval: cosine similarity between a query vector and every recipe vector.

The query vector is the slot's diet query, moved towards the client's preferences and away
from recipes the dietitian rejected:

``q = normalize(normalize(d + mean(p)) - beta * mean(r))``

where ``d`` is the diet query, ``p`` the preference queries, ``r`` the rejected recipes'
vectors and ``beta`` the feedback weight. This is Rocchio relevance feedback with negative
examples only: the dietitian's rejections are the only judgments a session has. Rejected
recipes are never returned, whatever their score.
"""

from collections.abc import Mapping
from typing import Final

import numpy as np
from numpy.typing import NDArray

from nutricart.domain.models import Recipe, RetrievalQuery, ScoredRecipe
from nutricart.retrieval.index import RecipeIndex

# Scores are rounded so a ranking does not depend on the last bits of a CPU's arithmetic.
_DIGITS: Final = 6


class DenseRetriever:
    """Implements the ``Retriever`` port over the committed index."""

    def __init__(
        self, index: RecipeIndex, recipes: Mapping[str, Recipe], *, feedback_weight: float = 0.0
    ) -> None:
        """Create the retriever.

        Args:
            index: The loaded recipe index.
            recipes: Every recipe in the library, by id.
            feedback_weight: How far rejected recipes push the query away; 0 turns
                relevance feedback off.
        """
        self._index = index
        self._recipes = recipes
        self._feedback_weight = feedback_weight
        self._rows = index.rows

    def query_vector(self, query: RetrievalQuery) -> NDArray[np.float32]:
        """The query's vector after preferences and feedback.

        Raises:
            ConfigError: A query text is not in the index.
        """
        vector = self._index.query_vector(query.text).astype(np.float64)
        if query.preference_texts:
            liked = np.mean([self._index.query_vector(text) for text in query.preference_texts], 0)
            vector = _unit(vector + liked)
        rows = [self._rows[item] for item in sorted(query.rejected) if item in self._rows]
        if rows and self._feedback_weight > 0:
            vector = _unit(vector - self._feedback_weight * self._index.vectors[rows].mean(0))
        return vector.astype(np.float32)

    def retrieve(self, query: RetrievalQuery) -> tuple[ScoredRecipe, ...]:
        """The ``query.k`` recipes for the query's meal slot most similar to the query.

        Ties are broken by recipe id, so the order is the same on every machine.

        Raises:
            ConfigError: A query text is not in the index.
        """
        scores = self._index.vectors @ self.query_vector(query)
        ranked = sorted(
            (
                (round(float(score), _DIGITS), recipe_id)
                for recipe_id, score in zip(self._index.manifest.recipe_ids, scores, strict=True)
                if recipe_id in self._recipes
                and recipe_id not in query.rejected
                and query.slot in self._recipes[recipe_id].meal_types
            ),
            key=lambda item: (-item[0], item[1]),
        )
        return tuple(
            ScoredRecipe(recipe_id=recipe_id, score=score) for score, recipe_id in ranked[: query.k]
        )


def _unit(vector: NDArray[np.float64]) -> NDArray[np.float64]:
    norm = float(np.linalg.norm(vector))
    return vector / norm if norm > 0 else vector
