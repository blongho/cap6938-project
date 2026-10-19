# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Nutrient facts for entity linking and verification (USDA FoodData Central by default)."""

from collections.abc import Sequence
from typing import Protocol

from nutricart.domain.models import FdcDataType, FoodNutrients, FoodSearchResult


class NutrientSource(Protocol):
    """Searches foods and returns their nutrients and portions."""

    @property
    def name(self) -> str:
        """Registry name, recorded in fixture keys and traces."""
        ...

    def search(
        self, query: str, *, limit: int, data_types: Sequence[FdcDataType]
    ) -> FoodSearchResult:
        """Return up to ``limit`` candidate foods of the given data types for a name."""
        ...

    def nutrients(self, fdc_id: int) -> FoodNutrients:
        """Return nutrients per 100 g and household portions for one food."""
        ...
