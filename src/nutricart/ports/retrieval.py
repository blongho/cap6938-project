# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Dense recipe retrieval and profile-aware reranking."""

from collections.abc import Sequence
from typing import Protocol

from nutricart.domain.models import ClientProfile, RankedRecipe, RetrievalQuery, ScoredRecipe


class Retriever(Protocol):
    """Returns candidate recipes for one meal-slot query, best first."""

    def retrieve(self, query: RetrievalQuery) -> tuple[ScoredRecipe, ...]:
        """Return up to ``query.k`` candidates."""
        ...


class Reranker(Protocol):
    """Reorders KG-safe candidates for one profile. Never adds candidates."""

    def ranked(
        self,
        query: RetrievalQuery,
        candidates: Sequence[ScoredRecipe],
        profile: ClientProfile,
    ) -> tuple[RankedRecipe, ...]:
        """Return ``candidates`` rescored and reordered, best first, with their signals."""
        ...
