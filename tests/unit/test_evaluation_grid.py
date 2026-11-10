# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The profile grid: its size, the independent oracle's reasoning, and a small run."""

import csv
import json
from decimal import Decimal
from pathlib import Path

import pytest

from nutricart.config import load_settings
from nutricart.domain.models import IngredientLine, Recipe
from nutricart.evaluation.grid import IndependentOracle, grid_profiles
from nutricart.evaluation.runner import run_grid
from nutricart.kg.loader import load_knowledge_graph
from tests.conftest import PROJECT_ROOT

KG_DIR = PROJECT_ROOT / "data" / "kg"


@pytest.fixture(scope="module")
def oracle() -> IndependentOracle:
    kg = load_knowledge_graph(KG_DIR)
    return IndependentOracle(KG_DIR, kg.resolve)


def recipe(*names: str) -> Recipe:
    return Recipe(
        id="r-test",
        title="Test recipe",
        meal_types=frozenset({"dinner"}),
        servings=1,
        ingredients=tuple(
            IngredientLine(raw=f"1 cup {name}", name=name, quantity=Decimal(1), unit="cup")
            for name in names
        ),
        source="test",
        license="CC-BY-4.0",
    )


def test_default_grid_has_3120_profiles(oracle: IndependentOracle) -> None:
    profiles = grid_profiles(
        oracle.diet_ids,
        oracle.allergen_ids,
        (1400, 1800, 2200, 2800),
        max_allergens=3,
        servings=1,
    )
    assert len(oracle.diet_ids) == 6
    assert len(oracle.allergen_ids) == 9
    assert len(profiles) == 6 * (1 + 9 + 36 + 84) * 4 == 3120
    assert len({(p.diet, p.allergens, p.kcal_per_day) for p in profiles}) == 3120


def test_hidden_milk_is_found_through_composition(oracle: IndependentOracle) -> None:
    assert "milk" in oracle.allergens_of("pesto")
    assert "milk" in oracle.allergens_of("whey")
    assert "milk" in oracle.allergens_of("ghee")
    assert "tree_nut" in oracle.allergens_of("pesto")
    assert "milk" not in oracle.allergens_of("tofu")


def test_diet_inclusion_is_transitive(oracle: IndependentOracle) -> None:
    assert {"vegan", "vegetarian", "pescatarian"} <= oracle.diets_in_force("vegan")
    assert oracle.diets_in_force("omnivore") == frozenset({"omnivore"})


def test_recipe_safety_and_fail_closed(oracle: IndependentOracle) -> None:
    milk = oracle.forbidden("omnivore", {"milk"})
    assert not oracle.recipe_safe(recipe("pesto", "chicken breast"), milk)
    assert oracle.recipe_safe(recipe("tofu"), milk)
    assert not oracle.recipe_safe(recipe("chicken breast"), oracle.forbidden("vegan", ()))
    assert not oracle.recipe_safe(recipe("zzz unknown food"), frozenset())


def test_small_grid_run_writes_metrics_and_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NUTRICART_PATHS__RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("NUTRICART_PATHS__TRACES_DIR", str(tmp_path / "traces"))
    settings = load_settings(root=PROJECT_ROOT, mode="offline", use_env_file=False)
    path = run_grid(settings, limit=6)
    payload = json.loads(path.read_text(encoding="utf-8"))
    overall = payload["metrics"]["overall"]
    assert overall["profiles"] == 6
    assert overall["errors"] == 0
    assert overall["unsafe_weeks"] == 0
    assert payload["metrics"]["filter_agreement"]["missed_allergens"] == 0
    assert payload["settings_sha256"]
    with (path.parent / "profiles.csv").open(encoding="utf-8") as handle:
        assert len(list(csv.DictReader(handle))) == 6


def test_classification_metrics_treat_rejection_as_positive() -> None:
    from nutricart.evaluation.grid import Agreement, classification

    metrics = classification(
        Agreement(pairs=10, caught=4, missed=1, false_alarms=1, cleared=4, examples=())
    )
    assert metrics == {
        "precision": 0.8,
        "recall": 0.8,
        "f1": 0.8,
        "specificity": 0.8,
        "accuracy": 0.8,
    }
