# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Retrieval follows preferences and rejections; reranking explains itself and never adds."""

from decimal import Decimal

import pytest

from nutricart.config import Settings
from nutricart.domain.models import ClientProfile, NutrientTotals, RetrievalQuery, ScoredRecipe
from nutricart.nutrition.table import NUTRITION_FILE, load_nutrition_table
from nutricart.nutrition.verifier import recipe_per_serving
from nutricart.recipes.library import RECIPES_FILE, load_recipes
from nutricart.retrieval.dense import DenseRetriever
from nutricart.retrieval.index import RecipeIndex, load_index, preference_text, query_text
from nutricart.retrieval.rerank import ProfileReranker
from tests.conftest import PROJECT_ROOT

DATA = PROJECT_ROOT / "data"
RECIPES = {recipe.id: recipe for recipe in load_recipes(DATA / RECIPES_FILE)}
TABLE = load_nutrition_table(DATA / NUTRITION_FILE)
INDEX = load_index(DATA / "index")
PER_SERVING = {key: recipe_per_serving(value, TABLE) for key, value in RECIPES.items()}


def client(**changes: object) -> ClientProfile:
    values: dict[str, object] = {
        "servings": 1,
        "kcal_per_day": 2000,
        "diet": "omnivore",
        "meal_slots": {"dinner": 7},
    }
    return ClientProfile.model_validate(values | changes)


def dinner_query(
    settings: Settings, *tags: str, rejected: frozenset[str] = frozenset()
) -> RetrievalQuery:
    return RetrievalQuery(
        slot="dinner",
        text=query_text(settings.embeddings, "Omnivore", "dinner"),
        k=500,
        preference_texts=tuple(preference_text(settings.embeddings, tag, "dinner") for tag in tags),  # type: ignore[arg-type]
        rejected=rejected,
    )


def rank_of(hits: tuple[ScoredRecipe, ...], recipe_id: str) -> int:
    return [hit.recipe_id for hit in hits].index(recipe_id)


def test_a_preference_pulls_matching_recipes_up(settings: Settings) -> None:
    retriever = DenseRetriever(INDEX, RECIPES)
    plain = retriever.retrieve(dinner_query(settings))
    mexican = retriever.retrieve(dinner_query(settings, "mexican"))
    assert rank_of(mexican, "beef-tacos") < rank_of(plain, "beef-tacos")


def test_a_rejected_recipe_is_never_returned_and_pushes_similar_ones_down(
    settings: Settings,
) -> None:
    rejected = frozenset({"teriyaki-salmon"})
    plain = DenseRetriever(INDEX, RECIPES, feedback_weight=0.5).retrieve(dinner_query(settings))
    pushed = DenseRetriever(INDEX, RECIPES, feedback_weight=0.5).retrieve(
        dinner_query(settings, rejected=rejected)
    )
    off = DenseRetriever(INDEX, RECIPES, feedback_weight=0.0).retrieve(
        dinner_query(settings, rejected=rejected)
    )
    assert "teriyaki-salmon" not in {hit.recipe_id for hit in pushed}
    assert "teriyaki-salmon" not in {hit.recipe_id for hit in off}
    assert rank_of(pushed, "salmon-rice-bowl") > rank_of(plain, "salmon-rice-bowl")
    # With feedback off, removing the recipe is the only effect.
    assert [hit for hit in plain if hit.recipe_id != "teriyaki-salmon"] == list(off)


def test_reranking_reorders_but_never_adds_and_every_signal_is_a_fraction(
    settings: Settings,
) -> None:
    query = dinner_query(settings, "mexican")
    candidates = DenseRetriever(INDEX, RECIPES).retrieve(query)[:20]
    ranked = ProfileReranker(INDEX, RECIPES, PER_SERVING, settings).ranked(
        query, candidates, client(preferences=frozenset({"mexican"}))
    )
    assert sorted(item.recipe_id for item in ranked) == sorted(c.recipe_id for c in candidates)
    assert [item.score for item in ranked] == sorted((item.score for item in ranked), reverse=True)
    for item in ranked:
        for value in (
            item.score,
            item.dense,
            item.cross_encoder,
            item.nutrient_fit,
            item.preference,
        ):
            assert 0.0 <= value <= 1.0
        assert item.matched == (RECIPES[item.recipe_id].tags & {"mexican"})


def test_preference_weight_alone_puts_matching_recipes_first(settings: Settings) -> None:
    only = settings.model_copy(
        update={
            "rerank": settings.rerank.model_copy(
                update={
                    "dense_weight": 0.0,
                    "cross_encoder_weight": 0.0,
                    "nutrient_fit_weight": 0.0,
                    "preference_weight": 1.0,
                }
            )
        }
    )
    query = dinner_query(settings, "italian")
    candidates = DenseRetriever(INDEX, RECIPES).retrieve(query)
    ranked = ProfileReranker(INDEX, RECIPES, PER_SERVING, only).ranked(
        query, candidates, client(preferences=frozenset({"italian"}))
    )
    italian = [item for item in ranked if "italian" in RECIPES[item.recipe_id].tags]
    assert italian
    assert ranked[: len(italian)] == tuple(italian)


@pytest.mark.parametrize(("kcal", "fit"), [(700, 1.0), (350, 0.0), (1400, 0.0)])
def test_a_serving_that_meets_the_meal_target_fits_best(
    settings: Settings, kcal: int, fit: float
) -> None:
    # Dinner is 35% of 2,000 kcal: 700 kcal, a portion of 1. Half or double is the bound.
    per_serving = {
        **PER_SERVING,
        "beef-tacos": NutrientTotals(
            kcal=Decimal(kcal), protein_g=Decimal(20), fat_g=Decimal(20), carb_g=Decimal(50)
        ),
    }
    query = dinner_query(settings)
    [item] = ProfileReranker(INDEX, RECIPES, per_serving, settings).ranked(
        query, [ScoredRecipe(recipe_id="beef-tacos", score=0.5)], client()
    )
    assert item.nutrient_fit == pytest.approx(fit)


def test_without_cross_encoder_scores_that_signal_is_zero(settings: Settings) -> None:
    bare = RecipeIndex(manifest=INDEX.manifest, vectors=INDEX.vectors, queries=INDEX.queries)
    query = dinner_query(settings)
    ranked = ProfileReranker(bare, RECIPES, PER_SERVING, settings).ranked(
        query, DenseRetriever(bare, RECIPES).retrieve(query)[:5], client()
    )
    assert {item.cross_encoder for item in ranked} == {0.0}
