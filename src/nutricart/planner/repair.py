# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The repair loop: swap meals until the week meets its nutrition targets, or give up.

Portions alone cannot fix a day whose recipes are too light even at the largest portion, or
a week short of protein. Each round looks at every target the week misses. For each day off
its energy target, worst first, it tries the unlocked meals of that day against the next
safe candidates of their slot, re-portions the day, and keeps the swap that brings the whole
week closest to its targets. A missed macronutrient target is an average over the week, so
one swap moves it little: it gets up to one swap per planned day in each round, each the best
over every unlocked meal of the week. A round that finds no improving swap ends the loop
early.

Only recipes from the slot's safe, ranked candidates are tried, so repair never adds an
unsafe recipe, never repeats one, and prefers better-ranked ones. Distance is the summed
shortfall beyond tolerance, relative to each target, so a week within tolerance scores 0 and
two missed targets weigh by how far each is missed.
"""

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Final

from nutricart.config import NutritionSettings, PlanningSettings
from nutricart.domain.models import ClientProfile, MealType, NutrientTotals, PlannedMeal
from nutricart.nutrition.verifier import PlanCheck, check_plan
from nutricart.planner.portions import EnergyShifts, portion
from nutricart.planner.selector import PROTEIN_SLOTS

_HUNDRED: Final = Decimal(100)
_ENERGY: Final = "kcal"


@dataclass(frozen=True, slots=True)
class Repaired:
    """The repaired week, how many rounds changed it, and whether it needed repair."""

    meals: tuple[PlannedMeal, ...]
    rounds: int
    needed: bool = False


@dataclass(frozen=True, slots=True)
class RepairContext:
    """Everything a repair needs besides the week itself."""

    profile: ClientProfile
    per_serving: Mapping[str, NutrientTotals]
    planning: PlanningSettings
    nutrition: NutritionSettings
    shifts: EnergyShifts
    proteins: Callable[[str], str | None]


def repair(
    meals: Sequence[PlannedMeal],
    ranked: Mapping[MealType, Sequence[str]],
    locked: Collection[tuple[int, MealType]],
    context: RepairContext,
) -> Repaired:
    """Swap meals for better-fitting safe candidates, for at most the configured rounds.

    Args:
        meals: The portioned week.
        ranked: Each slot's safe candidates, best first.
        locked: Meals no swap may touch.
        context: Profile, nutrients, settings and energy shifts.
    """
    current = tuple(meals)
    rounds = 0
    needed = bool(_check(current, context).deviations)
    for _ in range(context.planning.repair_rounds):
        check = _check(current, context)
        if not check.deviations:
            break
        changed = False
        for day in _failing_days(check):
            positions = [
                i
                for i, meal in enumerate(current)
                if meal.day == day and (meal.day, meal.slot) not in locked
            ]
            if (better := _best_swap(current, positions, ranked, context, check)) is not None:
                current, check, changed = better[0], better[1], True
        positions = [i for i, meal in enumerate(current) if (meal.day, meal.slot) not in locked]
        for _ in range(len({meal.day for meal in current})):
            if all(deviation.nutrient == _ENERGY for deviation in check.deviations):
                break
            if (better := _best_swap(current, positions, ranked, context, check)) is None:
                break
            current, check, changed = better[0], better[1], True
        if not changed:
            break
        rounds += 1
    return Repaired(meals=current, rounds=rounds, needed=needed)


def distance(check: PlanCheck) -> Decimal:
    """How far a week is outside its targets: 0 within tolerance."""
    return sum(
        (_excess(deviation.target, deviation.actual) for deviation in check.deviations), Decimal(0)
    )


def _excess(target: Decimal, actual: Decimal) -> Decimal:
    return abs(actual - target) / target if target else Decimal(0)


def _failing_days(check: PlanCheck) -> list[int]:
    days = [
        (-_excess(deviation.target, deviation.actual), int(deviation.scope.removeprefix("day ")))
        for deviation in check.deviations
        if deviation.nutrient == _ENERGY and deviation.scope.startswith("day ")
    ]
    return [day for _, day in sorted(days)]


def _best_swap(
    meals: tuple[PlannedMeal, ...],
    positions: Sequence[int],
    ranked: Mapping[MealType, Sequence[str]],
    context: RepairContext,
    check: PlanCheck,
) -> tuple[tuple[PlannedMeal, ...], PlanCheck] | None:
    used = {meal.recipe_id for meal in meals}
    best: tuple[Decimal, int, tuple[PlannedMeal, ...], PlanCheck] | None = None
    baseline = distance(check)
    for position in positions:
        meal = meals[position]
        tried = 0
        for rank, recipe_id in enumerate(ranked.get(meal.slot, ())):
            if tried >= context.planning.repair_candidates:
                break
            if recipe_id in used or not _varied(meals, position, recipe_id, context):
                continue
            tried += 1
            swapped = _swap(meals, position, recipe_id, context)
            swapped_check = _check(swapped, context)
            score = distance(swapped_check)
            if score < baseline and (best is None or (score, rank) < (best[0], best[1])):
                best = (score, rank, swapped, swapped_check)
    return None if best is None else (best[2], best[3])


def _varied(
    meals: Sequence[PlannedMeal], position: int, recipe_id: str, context: RepairContext
) -> bool:
    """Whether the swap keeps a different main protein from the same slot's next-door days."""
    meal = meals[position]
    if meal.slot not in PROTEIN_SLOTS or (protein := context.proteins(recipe_id)) is None:
        return True
    return all(
        context.proteins(other.recipe_id) != protein
        for other in meals
        if other.slot == meal.slot and abs(other.day - meal.day) == 1
    )


def _swap(
    meals: tuple[PlannedMeal, ...], position: int, recipe_id: str, context: RepairContext
) -> tuple[PlannedMeal, ...]:
    day = meals[position].day
    replaced = [
        meal.model_copy(update={"recipe_id": recipe_id}) if i == position else meal
        for i, meal in enumerate(meals)
    ]
    on_day = [i for i, meal in enumerate(replaced) if meal.day == day]
    portioned = portion(
        [replaced[i] for i in on_day],
        context.profile,
        context.per_serving,
        context.planning,
        context.nutrition,
        context.shifts,
    )
    for i, meal in zip(on_day, portioned, strict=True):
        replaced[i] = meal
    return tuple(replaced)


def _check(meals: Sequence[PlannedMeal], context: RepairContext) -> PlanCheck:
    return check_plan(
        meals, context.profile, context.per_serving, context.nutrition, context.shifts
    )
