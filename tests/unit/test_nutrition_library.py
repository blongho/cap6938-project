# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The committed nutrient table covers the recipe library, and every recipe is plausible."""

from pathlib import Path

import pytest

from nutricart.config import Settings
from nutricart.domain.models import IngredientNutrition, Recipe
from nutricart.nutrition import __main__ as report
from nutricart.nutrition.table import NUTRITION_FILE, load_nutrition_table, units_by_ingredient
from nutricart.nutrition.verifier import recipe_per_serving
from nutricart.recipes.library import RECIPES_FILE, load_recipes


@pytest.fixture(scope="module")
def recipes() -> tuple[Recipe, ...]:
    return load_recipes(Path(__file__).resolve().parents[2] / "data" / RECIPES_FILE)


@pytest.fixture(scope="module")
def table() -> dict[str, IngredientNutrition]:
    path = Path(__file__).resolve().parents[2] / "data" / NUTRITION_FILE
    return dict(load_nutrition_table(path))


def test_the_table_covers_every_ingredient_and_unit_the_library_uses(
    recipes: tuple[Recipe, ...], table: dict[str, IngredientNutrition]
) -> None:
    used = units_by_ingredient(recipes)
    # The table also holds the archive's needs it could meet (ADR-047).
    assert set(used) <= set(table)
    missing = sorted(
        f"{kg_id}: {unit}"
        for kg_id, units in used.items()
        for unit in units
        if unit not in table[kg_id].unit_weights
    )
    assert not missing


def test_every_recipe_has_plausible_energy_per_serving(
    recipes: tuple[Recipe, ...], table: dict[str, IngredientNutrition], settings: Settings
) -> None:
    outside = []
    for recipe in recipes:
        kcal = recipe_per_serving(recipe, table).kcal
        for meal in sorted(recipe.meal_types):
            low, high = settings.nutrition.serving_kcal[meal]
            if not low <= kcal <= high:
                outside.append(f"{recipe.id} as {meal}: {kcal} kcal, expected {low}-{high}")
    assert not outside, "\n".join(outside)


def test_the_report_prints_every_recipe(
    recipes: tuple[Recipe, ...], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(Path(__file__).resolve().parents[2])
    assert report.main([]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("recipe\tmeals\tkcal")
    assert len(lines) == len(recipes) + 1
    assert report.main(["--flagged"]) == 0
    assert len(capsys.readouterr().out.splitlines()) == 1
