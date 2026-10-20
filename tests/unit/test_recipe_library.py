# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The recipe library builds only from allowed sources, fails closed on unknown ingredients,
and covers every diet and allergen well enough to plan a week."""

import textwrap
from pathlib import Path
from typing import Any, get_args

import pytest
from pydantic import ValidationError

from nutricart.domain.errors import ConfigError
from nutricart.domain.models import ClientProfile, MealType, Recipe
from nutricart.domain.vocabulary import AllergenClass, Diet
from nutricart.kg.loader import load_knowledge_graph
from nutricart.kg.reasoner import KnowledgeGraphChecker
from nutricart.recipes.library import (
    ALLOWED_LICENSES,
    RECIPES_FILE,
    build_recipes,
    load_recipes,
    render_recipes,
    source_files,
)
from nutricart.recipes.source import IngredientEntry
from tests.conftest import PROJECT_ROOT

KG = load_knowledge_graph(PROJECT_ROOT / "data" / "kg")
RECIPES = load_recipes(PROJECT_ROOT / "data" / RECIPES_FILE)
CHECKER = KnowledgeGraphChecker(KG)
MAIN_MEALS: tuple[MealType, ...] = ("breakfast", "lunch", "dinner")
# Enough distinct safe recipes to fill a week of each meal without repeats.
MIN_PER_MAIN_MEAL = 10
MIN_SNACKS = 8
RESTRICTIVE_DIETS = [diet for diet in get_args(Diet) if diet not in {"omnivore", "low_carb"}]

GOOD_SOURCE = """
source: Test recipes
license: CC-BY-4.0
recipes:
  - id: toast
    title: Toast with butter
    meal_types: [breakfast]
    servings: 1
    ingredients:
      - [1, slice, bread]
      - [1, tsp, butter]
"""


def write_source(tmp_path: Path, content: str, name: str = "project/recipes.yaml") -> Path:
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(content), encoding="utf-8")
    return tmp_path


def errors_for(recipes_dir: Path) -> dict[str, list[str]]:
    with pytest.raises(ConfigError) as caught:
        build_recipes(recipes_dir, KG)
    return caught.value.errors


def compliant(profile: ClientProfile) -> list[Recipe]:
    forbidden = CHECKER.compile_constraints(profile)
    return [recipe for recipe in RECIPES if not CHECKER.check(recipe, forbidden)]


def profile(**fields: Any) -> ClientProfile:
    return ClientProfile.model_validate(
        {"servings": 1, "kcal_per_day": 2000, "diet": "omnivore", "meal_slots": {"dinner": 7}}
        | fields
    )


def test_a_valid_source_normalizes_with_kg_ids(tmp_path: Path) -> None:
    [recipe] = build_recipes(write_source(tmp_path, GOOD_SOURCE), KG)
    assert recipe.source == "Test recipes"
    assert recipe.license == "CC-BY-4.0"
    assert [line.kg_id for line in recipe.ingredients] == ["bread", "butter"]
    assert recipe.ingredients[0].raw == "1 slice bread"


def test_an_unknown_ingredient_fails_the_build(tmp_path: Path) -> None:
    source = GOOD_SOURCE.replace("[1, tsp, butter]", "[1, tsp, dragonfruit jam]")
    errors = errors_for(write_source(tmp_path, source))
    assert errors == {
        "project/recipes.yaml: toast": ["'dragonfruit jam' is not in the knowledge graph."]
    }


def test_a_license_off_the_allowlist_fails_the_build(tmp_path: Path) -> None:
    source = GOOD_SOURCE.replace("CC-BY-4.0", "CC-BY-NC-4.0")
    assert "project/recipes.yaml" in errors_for(write_source(tmp_path, source))


def test_an_id_used_by_two_files_fails_the_build(tmp_path: Path) -> None:
    write_source(tmp_path, GOOD_SOURCE, "project/one.yaml")
    errors = errors_for(write_source(tmp_path, GOOD_SOURCE, "project/two.yaml"))
    assert "project/two.yaml: toast" in errors


@pytest.mark.parametrize(
    "line",
    [[1, "tsp"], [1, "tsp", "salt", "fine", "extra"], [0, "g", "salt"], [1, "handful", "salt"]],
)
def test_malformed_ingredient_lines_are_rejected(line: list[object]) -> None:
    with pytest.raises(ValidationError):
        IngredientEntry.model_validate(line)


def test_a_line_reads_like_a_recipe_card() -> None:
    entry = IngredientEntry.model_validate([0.50, "piece", "onion", "red, diced"])
    assert entry.raw == "0.5 piece onion, red, diced"


def test_the_committed_file_is_what_the_sources_build() -> None:
    built = build_recipes(PROJECT_ROOT / "data" / "recipes", KG)
    assert render_recipes(built) == (PROJECT_ROOT / "data" / RECIPES_FILE).read_text(
        encoding="utf-8"
    )


def test_the_library_meets_the_planned_size() -> None:
    assert len(RECIPES) >= 150
    assert len({recipe.id for recipe in RECIPES}) == len(RECIPES)


def test_every_recipe_is_redistributable_and_fully_resolved() -> None:
    for recipe in RECIPES:
        assert recipe.license in ALLOWED_LICENSES
        assert recipe.source
        assert all(line.kg_id in KG.ingredient_ids for line in recipe.ingredients)


def test_no_recipe_is_unknown_to_the_checker() -> None:
    forbidden = CHECKER.compile_constraints(profile())
    assert all(CHECKER.check(recipe, forbidden) == () for recipe in RECIPES)


@pytest.mark.parametrize("diet", RESTRICTIVE_DIETS)
def test_each_diet_can_fill_a_week(diet: str) -> None:
    safe = compliant(profile(diet=diet))
    for meal in MAIN_MEALS:
        assert sum(meal in recipe.meal_types for recipe in safe) >= MIN_PER_MAIN_MEAL, meal
    assert sum("snack" in recipe.meal_types for recipe in safe) >= MIN_SNACKS


@pytest.mark.parametrize("allergen", get_args(AllergenClass))
def test_each_allergen_can_be_avoided_for_a_week(allergen: str) -> None:
    safe = compliant(profile(allergens=[allergen]))
    for meal in MAIN_MEALS:
        assert sum(meal in recipe.meal_types for recipe in safe) >= MIN_PER_MAIN_MEAL, meal
    assert sum("snack" in recipe.meal_types for recipe in safe) >= MIN_SNACKS


@pytest.mark.parametrize(
    ("recipe_id", "allergen", "path_contains"),
    [
        ("banana-protein-pancakes", "milk", "Whey"),
        ("pesto-pasta-salad", "tree_nut", "Pesto"),
        ("hummus-veggie-wrap", "sesame", "Hummus"),
        ("chicken-caesar-salad", "fish", "Caesar dressing"),
    ],
)
def test_hidden_allergen_cases_for_the_demo_are_caught(
    recipe_id: str, allergen: str, path_contains: str
) -> None:
    [recipe] = [recipe for recipe in RECIPES if recipe.id == recipe_id]
    forbidden = CHECKER.compile_constraints(profile(allergens=[allergen]))
    violations = CHECKER.check(recipe, forbidden)
    assert violations
    assert any(path_contains in " ".join(v.kg_path) for v in violations)


def test_only_the_project_folder_holds_sources(tmp_path: Path) -> None:
    # The imported archive keeps its rules file beside the library; it is not a source.
    write_source(tmp_path, "not: [a recipe source]\n", "archive/rules.yaml")
    assert source_files(tmp_path) == ()
