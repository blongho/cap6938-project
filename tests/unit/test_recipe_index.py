# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The recipe index holds every recipe and every planning query, and detects staleness."""

from decimal import Decimal
from pathlib import Path
from typing import get_args

import numpy as np
import pytest

from nutricart.config import Settings
from nutricart.domain.errors import ConfigError
from nutricart.domain.models import IngredientLine, MealType, Recipe
from nutricart.domain.vocabulary import DIET_LABELS, DIETS
from nutricart.recipes.library import RECIPES_FILE, load_recipes
from nutricart.retrieval.index import (
    MANIFEST_FILE,
    VECTORS_FILE,
    build_index,
    load_index,
    query_text,
    recipe_document,
    sha256,
    slot_query,
    write_index,
)
from tests.support import HashingEmbedder


def recipe(
    recipe_id: str, title: str, *names: str, meals: tuple[MealType, ...] = ("dinner",)
) -> Recipe:
    return Recipe(
        id=recipe_id,
        title=title,
        meal_types=frozenset(meals),
        servings=2,
        ingredients=tuple(
            IngredientLine(raw=name, name=name, quantity=Decimal(1), unit="g", kg_id=name)
            for name in names
        ),
        tags=frozenset({"quick"}),
        source="Test",
        license="CC-BY-4.0",
    )


def test_documents_and_queries_are_plain_sentences(settings: Settings) -> None:
    item = recipe("tofu-bowl", "Tofu bowl", "tofu", "rice", meals=("lunch", "dinner"))
    assert (
        recipe_document(item)
        == "Tofu bowl. Meal: dinner, lunch. Ingredients: tofu, rice. Tags: quick."
    )
    assert slot_query("Low-carb", "breakfast") == "Breakfast recipe suited to the low-carb diet"
    assert query_text(settings.embeddings, "Vegan", "dinner").startswith(
        f"{settings.embeddings.query_prefix} Dinner recipe"
    )
    no_prefix = settings.embeddings.model_copy(update={"query_prefix": ""})
    assert query_text(no_prefix, "Vegan", "dinner") == "Dinner recipe suited to the vegan diet"


def test_the_index_covers_every_recipe_and_every_diet_and_slot(
    settings: Settings, tmp_path: Path
) -> None:
    recipes = [recipe("a", "Lentil soup", "lentils"), recipe("b", "Steak", "beef")]
    vectors, queries, manifest = build_index(
        recipes, b"recipes", HashingEmbedder(), settings.embeddings
    )
    assert vectors.shape == (2, 32)
    assert len(queries) == len(DIETS) * len(get_args(MealType))
    assert manifest.recipe_ids == ("a", "b")
    assert manifest.recipes_sha256 == sha256(b"recipes")

    write_index(tmp_path, vectors, queries, manifest)
    loaded = load_index(tmp_path)
    assert loaded.manifest == manifest
    assert loaded.rows == {"a": 0, "b": 1}
    np.testing.assert_allclose(loaded.vectors, vectors)
    first = queries[0]
    np.testing.assert_allclose(loaded.query_vector(first.text), first.vector, atol=1e-6)


def test_a_damaged_or_missing_index_is_refused(settings: Settings, tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load_index(tmp_path)
    vectors, queries, manifest = build_index(
        [recipe("a", "Soup", "lentils")], b"x", HashingEmbedder(), settings.embeddings
    )
    write_index(tmp_path, vectors, queries, manifest)
    (tmp_path / VECTORS_FILE).write_bytes((tmp_path / VECTORS_FILE).read_bytes()[:-4] + b"\0\0\0\1")
    with pytest.raises(ConfigError):
        load_index(tmp_path)


def test_an_unknown_query_is_an_error(settings: Settings, tmp_path: Path) -> None:
    vectors, queries, manifest = build_index(
        [recipe("a", "Soup", "lentils")], b"x", HashingEmbedder(), settings.embeddings
    )
    write_index(tmp_path, vectors, queries, manifest)
    with pytest.raises(ConfigError):
        load_index(tmp_path).query_vector("something nobody indexed")


def test_the_committed_index_matches_the_recipes_and_settings(
    project_root: Path, settings: Settings
) -> None:
    recipes_path = project_root / "data" / RECIPES_FILE
    index = load_index(project_root / "data" / "index")
    manifest = index.manifest
    assert manifest.recipes_sha256 == sha256(recipes_path.read_bytes()), (
        "data/recipes/recipes.jsonl changed: run `uv run nox -s index`"
    )
    assert manifest.recipe_ids == tuple(item.id for item in load_recipes(recipes_path))
    assert (manifest.model, manifest.repository, manifest.revision) == (
        settings.embeddings.model,
        settings.embeddings.repository,
        settings.embeddings.revision,
    )
    expected = {
        query_text(settings.embeddings, DIET_LABELS[diet], slot)
        for diet in DIETS
        for slot in get_args(MealType)
    }
    assert set(index.queries) == expected
    assert (project_root / "data" / "index" / MANIFEST_FILE).is_file()
