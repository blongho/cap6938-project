# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Nutrient totals for recipes and plans, checked against the client's targets.

All arithmetic is ``Decimal``. A recipe's nutrients are computed per serving from the
committed nutrient table. A plan's day carries the energy of the meals planned for it: the
day's target is the daily energy times the shares of those meal slots, so a plan of dinners
only is held to the dinner share, not to the whole day. A revision can shift a meal's share,
as in "make Tuesday lighter", and the day is then held to the shifted target. Macronutrients
are checked on the average day of the week, because a single day may sensibly run high on
one of them.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Final

from nutricart.config import NutritionSettings
from nutricart.domain.errors import ConfigError
from nutricart.domain.models import (
    ClientProfile,
    DayNutrition,
    Deviation,
    IngredientLine,
    IngredientNutrition,
    MealType,
    NutrientTotals,
    PlannedMeal,
    Recipe,
)
from nutricart.nutrition.shares import energy_shares

_HUNDRED: Final = Decimal(100)
_STEP: Final = Decimal("0.1")
# Energy per gram of protein, fat and carbohydrate (Atwater general factors).
_KCAL_PER_G: Final = {"protein_g": Decimal(4), "fat_g": Decimal(9), "carb_g": Decimal(4)}
_MISSING: Final = "The nutrient table does not cover this recipe. Rebuild it with codegen."
ZERO: Final = NutrientTotals(
    kcal=Decimal(0), protein_g=Decimal(0), fat_g=Decimal(0), carb_g=Decimal(0)
)


@dataclass(frozen=True, slots=True)
class PlanCheck:
    """A plan's average day, each day, and every target it misses beyond tolerance."""

    average_day: NutrientTotals
    deviations: tuple[Deviation, ...]
    days: tuple[DayNutrition, ...] = ()

    @property
    def within_tolerance(self) -> bool:
        """Whether every target is met."""
        return not self.deviations


def line_grams(line: IngredientLine, table: Mapping[str, IngredientNutrition]) -> Decimal:
    """The grams one ingredient line weighs.

    Raises:
        ConfigError: The table has no row or no unit weight for the line.
    """
    if line.unit == "g":
        return line.quantity
    row = table.get(line.kg_id or "")
    weight = row.unit_weights.get(line.unit) if row is not None else None
    if weight is None:
        raise ConfigError(_MISSING, errors={line.name: [f"No weight for one {line.unit}."]})
    return line.quantity * weight.grams


def recipe_per_serving(recipe: Recipe, table: Mapping[str, IngredientNutrition]) -> NutrientTotals:
    """Energy and macronutrients of one serving, rounded to 0.1.

    Raises:
        ConfigError: An ingredient is missing from the table.
    """
    totals = {
        "kcal": Decimal(0),
        "protein_g": Decimal(0),
        "fat_g": Decimal(0),
        "carb_g": Decimal(0),
    }
    for line in recipe.ingredients:
        row = table.get(line.kg_id or "")
        if row is None:
            raise ConfigError(_MISSING, errors={recipe.id: [f"No nutrients for '{line.name}'."]})
        grams = line_grams(line, table)
        for nutrient in totals:
            totals[nutrient] += grams * getattr(row.per_100g, nutrient) / _HUNDRED
    servings = Decimal(recipe.servings)
    return NutrientTotals(**{name: _round(value / servings) for name, value in totals.items()})


def check_plan(
    meals: Sequence[PlannedMeal],
    profile: ClientProfile,
    per_serving: Mapping[str, NutrientTotals],
    settings: NutritionSettings,
    shifts: Mapping[tuple[int, MealType], Decimal] | None = None,
) -> PlanCheck:
    """Sum each day's planned meals and compare them with the targets.

    A meal's nutrients are one serving of its recipe times its scale, for one person; the
    household's size changes the shopping list, not each person's intake. ``shifts``
    multiplies a meal's share of the day's energy, by day and slot.

    Raises:
        ConfigError: A meal names a recipe ``per_serving`` lacks.
    """
    days: dict[int, dict[str, Decimal]] = {}
    slots: dict[int, set[MealType]] = {}
    shares = energy_shares(profile, settings)
    shares_of: dict[int, Decimal] = {}
    for meal in meals:
        nutrients = per_serving.get(meal.recipe_id)
        if nutrients is None:
            raise ConfigError(_MISSING, errors={meal.recipe_id: ["No nutrients for this recipe."]})
        day = days.setdefault(meal.day, dict.fromkeys(_TOTAL_FIELDS, Decimal(0)))
        for name in _TOTAL_FIELDS:
            day[name] += getattr(nutrients, name) * meal.scale
        if meal.slot not in slots.setdefault(meal.day, set()):
            slots[meal.day].add(meal.slot)
            shift = (shifts or {}).get((meal.day, meal.slot), Decimal(1))
            shares_of[meal.day] = shares_of.get(meal.day, Decimal(0)) + shares[meal.slot] * shift
    if not days:
        return PlanCheck(average_day=ZERO, deviations=())

    tolerance = Decimal(str(settings.energy_tolerance_pct)) / _HUNDRED
    kcal_per_day = Decimal(profile.kcal_per_day)
    deviations: list[Deviation] = []
    targets: list[Decimal] = []
    each_day: list[DayNutrition] = []
    for number in sorted(days):
        target = kcal_per_day * shares_of[number]
        targets.append(target)
        actual = days[number]["kcal"]
        if abs(actual - target) > target * tolerance:
            deviations.append(_deviation(f"day {number}", "kcal", target, actual))
        each_day.append(
            DayNutrition(
                day=number,
                target_kcal=_round(target),
                totals=NutrientTotals(
                    **{name: _round(value) for name, value in days[number].items()}
                ),
            )
        )

    count = Decimal(len(days))
    average = {
        name: sum((day[name] for day in days.values()), Decimal(0)) / count
        for name in _TOTAL_FIELDS
    }
    if profile.macro_targets is not None:
        energy = sum(targets, Decimal(0)) / count
        macro_tolerance = Decimal(str(settings.macro_tolerance_pct)) / _HUNDRED
        for name, target in macro_targets_for(profile, energy).items():
            if abs(average[name] - target) > target * macro_tolerance:
                deviations.append(_deviation("average day", name, target, average[name]))
    return PlanCheck(
        average_day=NutrientTotals(**{name: _round(value) for name, value in average.items()}),
        deviations=tuple(deviations),
        days=tuple(each_day),
    )


_TOTAL_FIELDS: Final = ("kcal", "protein_g", "fat_g", "carb_g")


def _deviation(scope: str, nutrient: str, target: Decimal, actual: Decimal) -> Deviation:
    return Deviation(scope=scope, nutrient=nutrient, target=_round(target), actual=_round(actual))  # type: ignore[arg-type]


def _round(value: Decimal) -> Decimal:
    return value.quantize(_STEP, rounding=ROUND_HALF_EVEN)


def macro_targets_for(profile: ClientProfile, energy: Decimal) -> dict[str, Decimal]:
    """Macronutrient targets in grams for the planned share of the average day."""
    if profile.macro_targets is None:
        return {}
    percents = {
        "protein_g": profile.macro_targets.protein_pct,
        "fat_g": profile.macro_targets.fat_pct,
        "carb_g": profile.macro_targets.carb_pct,
    }
    return {
        name: energy * Decimal(percent) / _HUNDRED / _KCAL_PER_G[name]
        for name, percent in percents.items()
    }
