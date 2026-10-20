# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Scale each meal to its share of the day's energy, in practical steps.

A meal's target is ``kcal_per_day * share(slot) * shift(meal)`` for one person, where the
shift is 1 unless a revision made the meal lighter or bigger. Its scale is the target divided
by the recipe's energy per serving, clamped to ``[scale_min, scale_max]`` and rounded to a
multiple of ``scale_step``, so no plan asks for 1.13 servings.

A day can still miss its target when a meal hits a bound, such as a light soup capped at two
servings. Such a day is balanced: one step at a time, the meal whose step brings the day
closest to its target moves, until no step helps. A day already within tolerance is left
alone, so each meal keeps its own slot's share whenever it can. The day's target is the one
the verifier checks: the daily energy times the shifted shares of the meals planned that day.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Final, get_args

from nutricart.config import NutritionSettings, PlanningSettings
from nutricart.domain.models import ClientProfile, MealType, NutrientTotals, PlannedMeal
from nutricart.nutrition.shares import energy_shares

EnergyShifts = Mapping[tuple[int, MealType], Decimal]

_HUNDRED: Final = Decimal(100)
_SLOT_ORDER: Final[tuple[MealType, ...]] = get_args(MealType)


@dataclass(frozen=True, slots=True)
class _Bounds:
    low: Decimal
    high: Decimal
    step: Decimal


def portion(
    meals: Sequence[PlannedMeal],
    profile: ClientProfile,
    per_serving: Mapping[str, NutrientTotals],
    planning: PlanningSettings,
    nutrition: NutritionSettings,
    shifts: EnergyShifts | None = None,
) -> tuple[PlannedMeal, ...]:
    """Return the meals with their scales set, in the order given.

    ``shifts`` multiplies a meal's share of the day's energy, by day and slot.
    """
    bounds = _Bounds(
        low=Decimal(str(planning.scale_min)),
        high=Decimal(str(planning.largest_scale(whole_day=profile.meals_cover_day))),
        step=Decimal(str(planning.scale_step)),
    )
    shares = energy_shares(profile, nutrition)
    kcal_per_day = Decimal(profile.kcal_per_day)
    kcal = [per_serving[meal.recipe_id].kcal for meal in meals]
    targets = [
        kcal_per_day * shares[meal.slot] * (shifts or {}).get((meal.day, meal.slot), Decimal(1))
        for meal in meals
    ]
    scales = [
        _nearest(target, energy, bounds) for target, energy in zip(targets, kcal, strict=True)
    ]

    tolerance = Decimal(str(nutrition.energy_tolerance_pct)) / _HUNDRED
    days: dict[int, list[int]] = {}
    for position, meal in enumerate(meals):
        days.setdefault(meal.day, []).append(position)
    for positions in days.values():
        target = sum((targets[i] for i in positions), Decimal(0))
        day = {i: (scales[i], kcal[i]) for i in positions}
        if _gap(day, target) > target * tolerance:
            # Ordered by slot, then position, so ties always resolve the same way.
            order = sorted(positions, key=lambda i: (_SLOT_ORDER.index(meals[i].slot), i))
            for i, scale in _balance(day, order, target, bounds).items():
                scales[i] = scale
    return tuple(
        meal.model_copy(update={"scale": scale}) for meal, scale in zip(meals, scales, strict=True)
    )


def _nearest(target: Decimal, kcal: Decimal, bounds: _Bounds) -> Decimal:
    """The scale that brings one meal closest to its own target."""
    raw = target / kcal if kcal > 0 else bounds.high
    clamped = min(max(raw, bounds.low), bounds.high)
    steps = (clamped / bounds.step).quantize(Decimal(1), rounding=ROUND_HALF_EVEN)
    return min(max(steps * bounds.step, bounds.low), bounds.high)


def _gap(day: Mapping[int, tuple[Decimal, Decimal]], target: Decimal) -> Decimal:
    return abs(sum((scale * kcal for scale, kcal in day.values()), Decimal(0)) - target)


def _balance(
    day: Mapping[int, tuple[Decimal, Decimal]],
    order: Sequence[int],
    target: Decimal,
    bounds: _Bounds,
) -> dict[int, Decimal]:
    """Move one meal one step at a time while a step brings the day closer to its target."""
    current = dict(day)
    while True:
        best: tuple[Decimal, int, Decimal] | None = None
        for i in order:
            scale, kcal = current[i]
            for moved in (scale + bounds.step, scale - bounds.step):
                if not bounds.low <= moved <= bounds.high:
                    continue
                distance = _gap({**current, i: (moved, kcal)}, target)
                if best is None or distance < best[0]:
                    best = (distance, i, moved)
        if best is None or best[0] >= _gap(current, target):
            return {i: scale for i, (scale, _) in current.items()}
        current[best[1]] = (best[2], current[best[1]][1])
