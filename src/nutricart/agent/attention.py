# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Attention routing: which meals the dietitian should look at before approving.

Reviewing every recipe invites rubber-stamping, so a few are flagged instead, most important
first:

* **substitution**: a revision changed the recipe's ingredients;
* **large portion**: the portion is above the usual largest, which only a meal carrying the
  client's whole day may be;
* **near the tolerance edge**: the meal's day is within its energy target, but only just;
* **low preference match**: the client has preferences and the recipe matches none.

An intake question would be a fourth reason, but a profile with open questions is never
planned, so no planned meal can be tied to one.
"""

from collections.abc import Collection, Mapping
from decimal import Decimal
from typing import Final

from nutricart.config import Settings
from nutricart.domain.models import FlagReason, MealRef, PlanResult, Recipe, ReviewFlag
from nutricart.planner.propose import VARIANT_SEPARATOR

_HUNDRED: Final = Decimal(100)
_ORDER: Final[tuple[FlagReason, ...]] = (
    "substitution",
    "large_portion",
    "near_tolerance",
    "low_preference",
)


def review_flags(
    result: PlanResult,
    recipes: Mapping[str, Recipe],
    settings: Settings,
    reviewed: Collection[MealRef],
) -> tuple[ReviewFlag, ...]:
    """At most the configured number of flags, most important first."""
    plan, profile = result.plan, result.profile
    if plan is None or profile is None:
        return ()
    tolerance = Decimal(str(settings.nutrition.energy_tolerance_pct)) / _HUNDRED
    edge = tolerance * Decimal(str(settings.review.edge_fraction))
    largest = Decimal(str(settings.planning.scale_max))
    near: dict[int, Decimal] = {}
    for day in plan.days:
        if day.target_kcal:
            gap = abs(day.totals.kcal - day.target_kcal) / day.target_kcal
            if edge < gap <= tolerance:
                near[day.day] = gap
    flags: list[tuple[int, Decimal, int, str, ReviewFlag]] = []
    for meal in plan.slots:
        recipe = recipes.get(meal.recipe_id)
        reasons: list[FlagReason] = []
        if VARIANT_SEPARATOR in meal.recipe_id:
            reasons.append("substitution")
        if meal.scale > largest:
            reasons.append("large_portion")
        if meal.day in near:
            reasons.append("near_tolerance")
        if profile.preferences and recipe is not None and not profile.preferences & recipe.tags:
            reasons.append("low_preference")
        if not reasons:
            continue
        ref = MealRef(day=meal.day, slot=meal.slot)
        flag = ReviewFlag(
            day=meal.day,
            slot=meal.slot,
            recipe_id=meal.recipe_id,
            reasons=tuple(reasons),
            reviewed=ref in reviewed,
        )
        rank = min(_ORDER.index(reason) for reason in reasons)
        flags.append((rank, -near.get(meal.day, Decimal(0)), meal.day, meal.slot, flag))
    flags.sort(key=lambda item: item[:4])
    return tuple(item[4] for item in flags[: settings.review.max_flagged])
