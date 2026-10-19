# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Recipe and plan totals are exact Decimal sums, checked against per-day and macro targets."""

from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from nutricart.config import Settings
from nutricart.domain.errors import ConfigError
from nutricart.domain.models import (
    ClientProfile,
    IngredientLine,
    IngredientNutrition,
    MacroTargets,
    NutrientTotals,
    PlannedMeal,
    Recipe,
    UnitWeight,
)
from nutricart.nutrition.verifier import check_plan, line_grams, recipe_per_serving
from tests.support import per_100g

TABLE = {
    "oats": IngredientNutrition(
        kg_id="oats",
        fdc_id=1,
        description="Oats",
        data_type="SR Legacy",
        linked_by="linker",
        link_score=0.9,
        per_100g=per_100g("380", "13", "6.5", "68"),
        unit_weights={"cup": UnitWeight(grams=Decimal(80), source="FDC 1: 1 cup = 80 g")},
    ),
    "milk": IngredientNutrition(
        kg_id="milk",
        fdc_id=2,
        description="Milk, whole",
        data_type="SR Legacy",
        linked_by="override",
        per_100g=per_100g("61", "3.2", "3.3", "4.8"),
        unit_weights={},
    ),
}


def line(quantity: str, unit: str, kg_id: str) -> IngredientLine:
    return IngredientLine(
        raw=f"{quantity} {unit} {kg_id}",
        name=kg_id,
        quantity=Decimal(quantity),
        unit=unit,
        kg_id=kg_id,
    )


def porridge(servings: int = 2) -> Recipe:
    return Recipe(
        id="porridge",
        title="Porridge",
        meal_types=frozenset({"breakfast"}),
        servings=servings,
        ingredients=(line("1", "cup", "oats"), line("250", "g", "milk")),
        source="Test",
        license="CC-BY-4.0",
    )


def profile(kcal: int = 2000, macros: MacroTargets | None = None) -> ClientProfile:
    return ClientProfile(
        servings=1,
        kcal_per_day=kcal,
        diet="omnivore",
        meal_slots={"breakfast": 7, "dinner": 7},
        macro_targets=macros,
    )


def totals(kcal: str, protein: str = "0", fat: str = "0", carb: str = "0") -> NutrientTotals:
    return per_100g(kcal, protein, fat, carb)


def test_grams_come_from_the_unit_weight() -> None:
    assert line_grams(line("1.5", "cup", "oats"), TABLE) == Decimal(120)
    assert line_grams(line("250", "g", "milk"), TABLE) == Decimal(250)


def test_a_unit_without_a_weight_is_a_gap() -> None:
    with pytest.raises(ConfigError):
        line_grams(line("1", "cup", "milk"), TABLE)


def test_a_recipe_is_summed_per_serving() -> None:
    # Oats: 80 g x 3.80 = 304 kcal; milk: 250 g x 0.61 = 152.5 kcal; two servings make
    # 228.25, rounded half to even.
    assert recipe_per_serving(porridge(), TABLE) == NutrientTotals(
        kcal=Decimal("228.2"),
        protein_g=Decimal("9.2"),
        fat_g=Decimal("6.7"),
        carb_g=Decimal("33.2"),
    )


def test_an_ingredient_missing_from_the_table_is_a_gap() -> None:
    recipe = porridge().model_copy(update={"ingredients": (line("1", "g", "salt"),)})
    with pytest.raises(ConfigError):
        recipe_per_serving(recipe, TABLE)


def test_each_day_is_held_to_the_shares_of_its_planned_slots(settings: Settings) -> None:
    per_serving = {"a": totals("500"), "b": totals("700")}
    meals = [
        PlannedMeal(day=1, slot="breakfast", recipe_id="a", scale=Decimal(1)),
        PlannedMeal(day=1, slot="dinner", recipe_id="b", scale=Decimal(1)),
        PlannedMeal(day=2, slot="dinner", recipe_id="b", scale=Decimal(1)),
    ]
    check = check_plan(meals, profile(), per_serving, settings.nutrition)
    # Day 1 target: 2000 x (0.25 + 0.35) = 1200, met exactly. Day 2 target: 700, met exactly.
    assert check.within_tolerance
    assert check.average_day.kcal == Decimal("950.0")


def test_a_day_outside_tolerance_is_reported(settings: Settings) -> None:
    meals = [PlannedMeal(day=3, slot="dinner", recipe_id="b", scale=Decimal("1.5"))]
    check = check_plan(meals, profile(), {"b": totals("700")}, settings.nutrition)
    assert not check.within_tolerance
    [deviation] = check.deviations
    assert (deviation.scope, deviation.nutrient) == ("day 3", "kcal")
    assert (deviation.target, deviation.actual) == (Decimal("700.0"), Decimal("1050.0"))


def test_macros_are_checked_on_the_average_day(settings: Settings) -> None:
    # Target 700 kcal at 20/30/50 %: 35 g protein, 23.3 g fat, 87.5 g carbohydrate.
    on_target = totals("700", "35", "23.3", "87.5")
    low_protein = totals("700", "20", "23.3", "87.5")
    macros = MacroTargets(protein_pct=20, fat_pct=30, carb_pct=50)
    meals = [PlannedMeal(day=1, slot="dinner", recipe_id="r", scale=Decimal(1))]
    assert check_plan(
        meals, profile(macros=macros), {"r": on_target}, settings.nutrition
    ).within_tolerance
    check = check_plan(meals, profile(macros=macros), {"r": low_protein}, settings.nutrition)
    assert [(d.scope, d.nutrient) for d in check.deviations] == [("average day", "protein_g")]


def test_an_unknown_recipe_is_a_gap_and_an_empty_plan_is_zero(settings: Settings) -> None:
    meals = [PlannedMeal(day=1, slot="dinner", recipe_id="x", scale=Decimal(1))]
    with pytest.raises(ConfigError):
        check_plan(meals, profile(), {}, settings.nutrition)
    assert check_plan([], profile(), {}, settings.nutrition).average_day.kcal == 0


@given(
    kcal=st.decimals(min_value=50, max_value=1500, places=1),
    scale=st.decimals(min_value="0.5", max_value=2, places=2),
)
def test_scaling_a_meal_scales_its_day_exactly(kcal: Decimal, scale: Decimal) -> None:
    from nutricart.config import load_settings
    from tests.conftest import PROJECT_ROOT

    settings = load_settings(root=PROJECT_ROOT, use_env_file=False, mode="offline")
    meals = [PlannedMeal(day=1, slot="dinner", recipe_id="r", scale=scale)]
    check = check_plan(meals, profile(), {"r": totals(str(kcal))}, settings.nutrition)
    assert check.average_day.kcal == (kcal * scale).quantize(Decimal("0.1"))
