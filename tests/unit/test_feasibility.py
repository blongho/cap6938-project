# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Conflict detection asks which restriction to relax instead of producing a bad plan."""

from decimal import Decimal

import pytest

from nutricart.config import Settings
from nutricart.domain.errors import ConstraintConflict
from nutricart.domain.models import ClientProfile, IngredientLine, NutrientTotals, Recipe
from nutricart.kg.loader import load_knowledge_graph
from nutricart.kg.reasoner import KnowledgeGraphChecker
from nutricart.nutrition.table import NUTRITION_FILE, load_nutrition_table
from nutricart.nutrition.verifier import recipe_per_serving
from nutricart.planner.feasibility import FeasibilityCheck
from nutricart.recipes.library import RECIPES_FILE, load_recipes
from tests.conftest import PROJECT_ROOT

DATA = PROJECT_ROOT / "data"
KG = load_knowledge_graph(DATA / "kg")
CHECKER = KnowledgeGraphChecker(KG)
RECIPES = {recipe.id: recipe for recipe in load_recipes(DATA / RECIPES_FILE)}
TABLE = load_nutrition_table(DATA / NUTRITION_FILE)
PER_SERVING = {key: recipe_per_serving(value, TABLE) for key, value in RECIPES.items()}


def looser(diet: str) -> str:
    included = KG.diets_in_force(diet)
    return included[1] if len(included) > 1 else "omnivore"


def client(**changes: object) -> ClientProfile:
    values: dict[str, object] = {
        "servings": 1,
        "kcal_per_day": 2800,
        "diet": "vegan",
        "meal_slots": {"lunch": 7, "dinner": 7},
    }
    return ClientProfile.model_validate(values | changes)


@pytest.fixture
def check(settings: Settings) -> FeasibilityCheck:
    return FeasibilityCheck(CHECKER, RECIPES, PER_SERVING, settings, looser)


def test_scenario_3_asks_which_restriction_to_relax(check: FeasibilityCheck) -> None:
    profile = client(
        allergens=frozenset({"peanut", "tree_nut", "soy"}), exclusions=frozenset({"legume"})
    )
    with pytest.raises(ConstraintConflict) as caught:
        check.check(profile, {"lunch": 7, "dinner": 7})
    assert "the exclusion of legume" in caught.value.message
    assert len(caught.value.message) <= 200
    reasons = caught.value.errors["constraints"]
    assert any(reason.startswith("Only 2 safe lunch recipes") for reason in reasons)
    assert any(reason.startswith("Without the exclusion of legume,") for reason in reasons)


def test_a_plannable_profile_passes(check: FeasibilityCheck) -> None:
    check.check(client(), {"lunch": 7, "dinner": 7})


def test_unavailable_recipes_count_against_the_week(check: FeasibilityCheck) -> None:
    profile = client(diet="omnivore", meal_slots={"snack": 7})
    snacks = {key for key, recipe in RECIPES.items() if "snack" in recipe.meal_types}
    with pytest.raises(ConstraintConflict) as caught:
        check.check(profile, {"snack": 7}, unavailable=frozenset(sorted(snacks)[:-3]))
    assert caught.value.errors["constraints"][0].startswith("Only 3 safe snack recipes")


def test_an_unreachable_energy_target_is_a_conflict_too(settings: Settings) -> None:
    light = {
        name: Recipe(
            id=name,
            title=name,
            meal_types=frozenset({"dinner"}),
            servings=1,
            ingredients=(
                IngredientLine(
                    raw="rice", name="rice", quantity=Decimal(50), unit="g", kg_id="rice"
                ),
            ),
            source="Test",
            license="CC-BY-4.0",
        )
        for name in ("a", "b")
    }
    per_serving = {
        name: NutrientTotals(
            kcal=Decimal(200), protein_g=Decimal(5), fat_g=Decimal(1), carb_g=Decimal(40)
        )
        for name in light
    }
    check = FeasibilityCheck(CHECKER, light, per_serving, settings, looser)
    profile = client(diet="omnivore", kcal_per_day=4000, meal_slots={"dinner": 2})
    with pytest.raises(ConstraintConflict) as caught:
        check.check(profile, {"dinner": 2})
    assert "at most 400 kcal" in caught.value.errors["constraints"][0]
    assert "relaxing any single restriction would not be enough" in caught.value.message
