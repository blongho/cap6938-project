# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Scale each meal to its share of the day's energy, in practical steps.

A meal's target is ``kcal_per_day * share(slot)`` for one person. Its scale is the target
divided by the recipe's energy per serving, clamped to ``[scale_min, scale_max]`` and rounded
to a multiple of ``scale_step``, so no plan asks for 1.13 servings. The verifier then checks
how close the rounded week lands.
"""

from collections.abc import Mapping, Sequence
from decimal import ROUND_HALF_EVEN, Decimal

from nutricart.config import NutritionSettings, PlanningSettings
from nutricart.domain.models import ClientProfile, NutrientTotals, PlannedMeal


def portion(
    meals: Sequence[PlannedMeal],
    profile: ClientProfile,
    per_serving: Mapping[str, NutrientTotals],
    planning: PlanningSettings,
    nutrition: NutritionSettings,
) -> tuple[PlannedMeal, ...]:
    """Return the meals with their scales set."""
    step = Decimal(str(planning.scale_step))
    low = Decimal(str(planning.scale_min))
    high = Decimal(str(planning.scale_max))
    scaled = []
    for meal in meals:
        share = Decimal(str(nutrition.slot_energy_shares[meal.slot]))
        target = Decimal(profile.kcal_per_day) * share
        kcal = per_serving[meal.recipe_id].kcal
        raw = target / kcal if kcal > 0 else high
        steps = (min(max(raw, low), high) / step).quantize(Decimal(1), rounding=ROUND_HALF_EVEN)
        scale = min(max(steps * step, low), high)
        scaled.append(meal.model_copy(update={"scale": scale}))
    return tuple(scaled)
