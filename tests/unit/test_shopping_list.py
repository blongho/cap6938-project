# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The list merges the week's ingredients, scales them to the household and rounds them up to
amounts a shopper can buy, in the unit they buy them by."""

from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from nutricart.config import Settings, load_settings
from nutricart.domain.models import MealPlan, NutrientTotals, PlannedMeal
from nutricart.kg.loader import load_knowledge_graph, normalize_name
from nutricart.nutrition.table import NUTRITION_FILE, load_nutrition_table
from nutricart.nutrition.verifier import line_grams
from nutricart.recipes.library import RECIPES_FILE, load_recipes
from nutricart.shopping.builder import build_shopping_list, meal_amounts
from nutricart.shopping.units import (
    GRAMS_PER_OUNCE,
    by_count,
    by_fluid_ounce,
    by_spoon,
    by_weight,
    format_quantity,
    kind_of,
    round_up,
)
from tests.conftest import PROJECT_ROOT

DATA = PROJECT_ROOT / "data"
RECIPES = {recipe.id: recipe for recipe in load_recipes(DATA / RECIPES_FILE)}
TABLE = load_nutrition_table(DATA / NUTRITION_FILE)
KG = load_knowledge_graph(DATA / "kg")
SHOPPING = load_settings(root=PROJECT_ROOT, mode="offline", use_env_file=False).shopping
ZERO = NutrientTotals(kcal=Decimal(0), protein_g=Decimal(0), fat_g=Decimal(0), carb_g=Decimal(0))


def name_of(kg_id: str) -> str:
    return normalize_name(KG.buy_name(kg_id))


def week(*meals: tuple[str, str]) -> MealPlan:
    return MealPlan(
        slots=tuple(
            PlannedMeal(day=day, slot="dinner", recipe_id=recipe_id, scale=Decimal(scale))
            for day, (recipe_id, scale) in enumerate(meals, start=1)
        ),
        totals=ZERO,
    )


def recipe_with(*units: str) -> str:
    """A library recipe that measures some ingredient in exactly these units."""
    for recipe in RECIPES.values():
        if {line.unit for line in recipe.ingredients} >= set(units):
            return recipe.id
    raise AssertionError(f"no recipe uses {units}")


def uses(recipe_id: str, kg_id: str, unit: str) -> bool:
    return any(line.kg_id == kg_id and line.unit == unit for line in RECIPES[recipe_id].ingredients)


# --- Units ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("units", "kind"),
    [
        ({"tsp"}, "spoon"),
        ({"pinch", "tsp", "tbsp"}, "spoon"),
        ({"ml"}, "liquid"),
        ({"ml", "tbsp"}, "liquid"),
        ({"can"}, "count"),
        ({"can", "g"}, "count"),
        ({"piece", "g"}, "count"),
        ({"piece", "slice"}, "weight"),
        ({"g"}, "weight"),
        ({"cup"}, "weight"),
        ({"g", "tbsp"}, "weight"),
    ],
)
def test_the_units_used_decide_how_an_item_is_bought(units: set[str], kind: str) -> None:
    assert kind_of(units) == kind


def test_rounding_goes_up_and_ignores_division_noise() -> None:
    assert round_up(Decimal("11.2"), Decimal(1)) == 12
    assert round_up(Decimal("2.0000000001"), Decimal(1)) == 2
    assert round_up(Decimal("0.26"), Decimal("0.25")) == Decimal("0.50")


def test_weights_become_ounces_then_quarter_pounds(settings: Settings) -> None:
    shopping = settings.shopping
    assert by_weight(Decimal(340), shopping) == (Decimal(12), "oz")
    assert by_weight(GRAMS_PER_OUNCE * 16, shopping) == (Decimal("1.00"), "lb")
    assert by_weight(Decimal(1000), shopping) == (Decimal("2.25"), "lb")


def test_spoons_stay_spoons_up_to_half_a_cup(settings: Settings) -> None:
    shopping = settings.shopping
    teaspoon, tablespoon = Decimal("4.92892"), Decimal("14.7868")
    assert by_spoon(teaspoon * 2, shopping) == (Decimal("2.00"), "tsp")
    assert by_spoon(teaspoon * 3, shopping) == (Decimal("1.0"), "tbsp")
    assert by_spoon(tablespoon * Decimal("5.2"), shopping) == (Decimal("5.5"), "tbsp")
    assert by_spoon(tablespoon * 49, shopping) == (Decimal(25), "fl oz")


def test_liquids_are_bought_by_the_fluid_ounce(settings: Settings) -> None:
    assert by_fluid_ounce(Decimal(1000), settings.shopping) == (Decimal(34), "fl oz")


def test_counts_are_whole() -> None:
    assert by_count(Decimal("2.25"), "can") == (Decimal(3), "can")


def test_quantities_print_as_people_write_them() -> None:
    assert format_quantity(Decimal("12.00")) == "12"
    assert format_quantity(Decimal("1.50")) == "1.5"
    assert format_quantity(Decimal("1E+1")) == "10"


# --- The builder ------------------------------------------------------------------------


def test_lines_scale_to_the_household_and_merge_by_ingredient(settings: Settings) -> None:
    recipe = RECIPES[recipe_with("clove")]
    garlic = sum(line.quantity for line in recipe.ingredients if line.kg_id == "garlic")
    plan = week((recipe.id, "1.5"))
    listed = build_shopping_list(
        plan, servings=4, recipes=RECIPES, table=TABLE, name_of=name_of, settings=settings.shopping
    )
    [item] = [item for item in listed.items if item.kg_id == "garlic"]
    expected = round_up(garlic * Decimal("1.5") * 4 / recipe.servings, Decimal(1))
    assert (item.quantity, item.unit) == (expected, "clove")
    assert item.recipe_ids == (recipe.id,)
    assert item.name == "garlic"


def test_a_count_unit_absorbs_weighed_lines(settings: Settings) -> None:
    by_can = next(r for r in RECIPES.values() if uses(r.id, "tuna", "can"))
    by_gram = next(r for r in RECIPES.values() if uses(r.id, "tuna", "g"))
    listed = build_shopping_list(
        week((by_can.id, "1"), (by_gram.id, "1")),
        servings=1,
        recipes=RECIPES,
        table=TABLE,
        name_of=name_of,
        settings=settings.shopping,
    )
    [tuna] = [item for item in listed.items if item.kg_id == "tuna"]
    assert tuna.unit == "can"
    assert tuna.recipe_ids == (by_can.id, by_gram.id)


def test_tap_water_is_never_bought(settings: Settings) -> None:
    with_water = next(
        r for r in RECIPES.values() if any(line.kg_id == "water" for line in r.ingredients)
    )
    listed = build_shopping_list(
        week((with_water.id, "1")),
        servings=2,
        recipes=RECIPES,
        table=TABLE,
        name_of=name_of,
        settings=settings.shopping,
    )
    assert "water" not in {item.kg_id for item in listed.items}
    order = [(item.pantry, item.name) for item in listed.items]
    assert order == sorted(order)


def test_pantry_staples_stay_on_the_list_last_under_their_buy_name(settings: Settings) -> None:
    recipe = next(
        r for r in RECIPES.values() if any(line.kg_id == "cinnamon" for line in r.ingredients)
    )
    listed = build_shopping_list(
        week((recipe.id, "1")),
        servings=1,
        recipes=RECIPES,
        table=TABLE,
        name_of=name_of,
        settings=settings.shopping,
    )
    flags = [item.pantry for item in listed.items]
    assert flags == sorted(flags)
    assert not all(flags)
    [cinnamon] = [item for item in listed.items if item.kg_id == "cinnamon"]
    assert cinnamon.pantry
    assert cinnamon.name == "ground cinnamon"


def test_every_pantry_staple_is_a_graph_ingredient(settings: Settings) -> None:
    assert settings.shopping.pantry <= KG.ingredient_ids


@given(
    meals=st.lists(
        st.tuples(
            st.sampled_from(sorted(RECIPES)),
            st.sampled_from(["0.5", "0.75", "1", "1.25", "1.5", "2"]),
        ),
        min_size=1,
        max_size=7,
    ),
    servings=st.integers(min_value=1, max_value=8),
)
def test_every_ingredient_is_listed_and_never_rounded_down(
    meals: list[tuple[str, str]], servings: int
) -> None:
    plan = week(*meals)
    listed = build_shopping_list(
        plan,
        servings=servings,
        recipes=RECIPES,
        table=TABLE,
        name_of=name_of,
        settings=SHOPPING,
    )
    needed: dict[str, Decimal] = {}
    for meal in plan.slots:
        recipe = RECIPES[meal.recipe_id]
        for line in recipe.ingredients:
            if line.kg_id and line.kg_id not in SHOPPING.not_bought:
                grams = line_grams(line, TABLE) * meal.scale * servings / recipe.servings
                needed[line.kg_id] = needed.get(line.kg_id, Decimal(0)) + grams
    items = {item.kg_id: item for item in listed.items}
    assert set(items) == set(needed)
    for kg_id, grams in needed.items():
        item = items[kg_id]
        assert item.grams is not None
        assert abs(item.grams - grams) <= Decimal("0.05")
        if item.unit in {"oz", "lb"}:
            per_unit = GRAMS_PER_OUNCE * (16 if item.unit == "lb" else 1)
            assert item.quantity * per_unit >= grams - Decimal("0.05")


def test_a_meals_amounts_scale_to_the_household_portion() -> None:
    recipe = RECIPES["spinach-feta-quiche"]
    meal = PlannedMeal(day=1, slot="lunch", recipe_id=recipe.id, scale=Decimal("0.5"))
    amounts = {line.name: amount for line, amount in meal_amounts(meal, recipe, 4)}
    # Two people's worth of a four-serving quiche: half of each line.
    assert amounts["wheat flour"] == Decimal(90)
    assert amounts["egg"] == Decimal("2.5")
