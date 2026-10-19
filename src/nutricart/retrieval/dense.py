# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Dense retrieval: cosine similarity between a query vector and every recipe vector."""

from collections.abc import Mapping
from typing import Final

from nutricart.domain.models import Recipe, RetrievalQuery, ScoredRecipe
from nutricart.retrieval.index import RecipeIndex

# Scores are rounded so a ranking does not depend on the last bits of a CPU's arithmetic.
_DIGITS: Final = 6


class DenseRetriever:
    """Implements the ``Retriever`` port over the committed index."""

    def __init__(self, index: RecipeIndex, recipes: Mapping[str, Recipe]) -> None:
        """Create the retriever.

        Args:
            index: The loaded recipe index.
            recipes: Every recipe in the library, by id.
        """
        self._index = index
        self._recipes = recipes

    def retrieve(self, query: RetrievalQuery) -> tuple[ScoredRecipe, ...]:
        """The ``query.k`` recipes for the query's meal slot most similar to the query.

        Ties are broken by recipe id, so the order is the same on every machine.

        Raises:
            ConfigError: The query is not in the index.
        """
        scores = self._index.vectors @ self._index.query_vector(query.text)
        ranked = sorted(
            (
                (round(float(score), _DIGITS), recipe_id)
                for recipe_id, score in zip(self._index.manifest.recipe_ids, scores, strict=True)
                if recipe_id in self._recipes and query.slot in self._recipes[recipe_id].meal_types
            ),
            key=lambda item: (-item[0], item[1]),
        )
        return tuple(
            ScoredRecipe(recipe_id=recipe_id, score=score) for score, recipe_id in ranked[: query.k]
        )
