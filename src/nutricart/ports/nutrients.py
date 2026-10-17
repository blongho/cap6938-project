# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Nutrient facts for entity linking and verification (USDA FoodData Central by default)."""

from typing import Protocol

from nutricart.domain.models import FoodNutrients, FoodSearchResult


class NutrientSource(Protocol):
    """Searches foods and returns their nutrients and portions."""

    def search(self, query: str, *, limit: int) -> FoodSearchResult:
        """Return up to ``limit`` candidate foods for an ingredient name."""
        ...

    def nutrients(self, fdc_id: int) -> FoodNutrients:
        """Return nutrients per 100 g and household portions for one food."""
        ...
