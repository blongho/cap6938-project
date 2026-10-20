# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Retrieval, selection and portions produce a safe, varied week, or refuse with a reason."""

from decimal import Decimal
from pathlib import Path

import numpy as np
import pytest
from hypothesis import given
from hypothesis import strategies as st

from nutricart.config import Settings, load_settings
from nutricart.domain.errors import ConstraintConflict, InfeasiblePlan
from nutricart.domain.models import (
    ClientProfile,
    IndexManifest,
    IngredientLine,
    MealRef,
    MealType,
    MealWish,
    NutrientTotals,
    PlanEdits,
    PlannedMeal,
    Recipe,
    RetrievalQuery,
    ScoredRecipe,
)
from nutricart.domain.vocabulary import ALLERGEN_CLASSES, DIETS
from nutricart.kg.loader import load_knowledge_graph
from nutricart.nutrition.table import NUTRITION_FILE, load_nutrition_table
from nutricart.nutrition.verifier import check_plan
from nutricart.planner.portions import portion
from nutricart.planner.propose import Planner
from nutricart.planner.selector import main_protein, select_week
from nutricart.recipes.library import RECIPES_FILE, load_recipes
from nutricart.retrieval.dense import DenseRetriever
from nutricart.retrieval.index import RecipeIndex, load_index
from nutricart.service import build_planner
from tests.conftest import PROJECT_ROOT

DATA = PROJECT_ROOT / "data"
RECIPES = {recipe.id: recipe for recipe in load_recipes(DATA / RECIPES_FILE)}
TABLE = load_nutrition_table(DATA / NUTRITION_FILE)
INDEX = load_index(DATA / "index")


def scored(*items: tuple[str, float]) -> list[ScoredRecipe]:
    return [ScoredRecipe(recipe_id=recipe_id, score=score) for recipe_id, score in items]


def no_similarity(first: str, second: str) -> float:
    return 0.0


def profile(**changes: object) -> ClientProfile:
    values: dict[str, object] = {
        "servings": 2,
        "kcal_per_day": 2000,
        "diet": "omnivore",
        "meal_slots": {"breakfast": 7, "lunch": 7, "dinner": 7},
    }
    return ClientProfile.model_validate(values | changes)


# --- Retrieval --------------------------------------------------------------------------


def tiny_index() -> RecipeIndex:
    vectors = np.asarray([[1, 0], [0.6, 0.8], [0, 1]], dtype=np.float32)
    manifest = IndexManifest(
        model="test",
        repository="test/test",
        revision="0" * 40,
        dimension=2,
        recipes_sha256="0" * 64,
        vectors_sha256="0" * 64,
        recipe_ids=("a", "b", "c"),
    )
    return RecipeIndex(
        manifest=manifest, vectors=vectors, queries={"q": np.asarray([1, 0], dtype=np.float32)}
    )


def library(*items: tuple[str, tuple[MealType, ...]]) -> dict[str, Recipe]:
    return {
        recipe_id: Recipe(
            id=recipe_id,
            title=recipe_id,
            meal_types=frozenset(meals),
            servings=1,
            ingredients=(IngredientLine(raw="x", name="x", quantity=Decimal(1), unit="g"),),
            source="Test",
            license="CC-BY-4.0",
        )
        for recipe_id, meals in items
    }


def test_retrieval_ranks_by_cosine_within_the_slot() -> None:
    recipes = library(("a", ("dinner",)), ("b", ("dinner", "lunch")), ("c", ("dinner",)))
    hits = DenseRetriever(tiny_index(), recipes).retrieve(
        RetrievalQuery(slot="dinner", text="q", k=2)
    )
    assert [(hit.recipe_id, hit.score) for hit in hits] == [("a", 1.0), ("b", 0.6)]
    lunch = DenseRetriever(tiny_index(), recipes).retrieve(
        RetrievalQuery(slot="lunch", text="q", k=5)
    )
    assert [hit.recipe_id for hit in lunch] == ["b"]


# --- Selection --------------------------------------------------------------------------


def test_no_recipe_repeats_and_infeasible_weeks_are_refused() -> None:
    candidates: dict[MealType, list[ScoredRecipe]] = {"dinner": scored(("a", 0.9), ("b", 0.8))}
    meals = select_week(
        candidates, {"dinner": 2}, similarity=no_similarity, proteins={}, mmr_lambda=0.7
    )
    assert [(meal.day, meal.recipe_id) for meal in meals] == [(1, "a"), (2, "b")]
    with pytest.raises(InfeasiblePlan) as caught:
        select_week(
            candidates, {"dinner": 3}, similarity=no_similarity, proteins={}, mmr_lambda=0.7
        )
    assert "dinner" in caught.value.errors


def test_variety_outweighs_a_small_relevance_gap() -> None:
    candidates: dict[MealType, list[ScoredRecipe]] = {
        "dinner": scored(("a", 0.9), ("a2", 0.88), ("z", 0.8))
    }

    def similarity(first: str, second: str) -> float:
        return 0.95 if {first, second} == {"a", "a2"} else 0.1

    meals = select_week(
        candidates, {"dinner": 2}, similarity=similarity, proteins={}, mmr_lambda=0.7
    )
    assert [meal.recipe_id for meal in meals] == ["a", "z"]


def test_the_main_protein_does_not_repeat_on_consecutive_days_unless_forced() -> None:
    candidates: dict[MealType, list[ScoredRecipe]] = {
        "dinner": scored(("c1", 0.9), ("c2", 0.89), ("f1", 0.5))
    }
    proteins = {"c1": "chicken", "c2": "chicken", "f1": "salmon"}
    meals = select_week(
        candidates, {"dinner": 3}, similarity=no_similarity, proteins=proteins, mmr_lambda=0.7
    )
    assert [meal.recipe_id for meal in meals] == ["c1", "f1", "c2"]
    forced = select_week(
        {"dinner": scored(("c1", 0.9), ("c2", 0.8))},
        {"dinner": 2},
        similarity=no_similarity,
        proteins=proteins,
        mmr_lambda=0.7,
    )
    assert [meal.recipe_id for meal in forced] == ["c1", "c2"]


def test_the_main_protein_is_the_largest_protein_source() -> None:
    assert main_protein(RECIPES["black-bean-soup"], TABLE) == "black_beans"
    low_protein = [recipe for recipe in RECIPES.values() if main_protein(recipe, TABLE) is None]
    assert low_protein


# --- Portions ---------------------------------------------------------------------------


def test_portions_hit_the_slot_share_in_quarter_steps_within_bounds(settings: Settings) -> None:
    per_serving = {
        "light": NutrientTotals(
            kcal=Decimal(300), protein_g=Decimal(0), fat_g=Decimal(0), carb_g=Decimal(0)
        ),
        "tiny": NutrientTotals(
            kcal=Decimal(100), protein_g=Decimal(0), fat_g=Decimal(0), carb_g=Decimal(0)
        ),
        "huge": NutrientTotals(
            kcal=Decimal(3000), protein_g=Decimal(0), fat_g=Decimal(0), carb_g=Decimal(0)
        ),
    }
    # One dinner a day, so no other meal can make up a day the bounds leave short or over.
    meals = [
        PlannedMeal(day=day, slot="dinner", recipe_id=recipe_id, scale=Decimal(1))
        for day, recipe_id in enumerate(("light", "tiny", "huge"), start=1)
    ]
    scaled = portion(meals, profile(), per_serving, settings.planning, settings.nutrition)
    # Dinner target: 2,000 x 0.35 = 700 kcal. 700/300 = 2.33 -> 2.0 (the cap).
    assert [meal.scale for meal in scaled] == [Decimal("2.00"), Decimal("2.0"), Decimal("0.5")]
    exact = portion(
        [PlannedMeal(day=1, slot="dinner", recipe_id="x", scale=Decimal(1))],
        profile(),
        {"x": per_serving["light"].model_copy(update={"kcal": Decimal(560)})},
        settings.planning,
        settings.nutrition,
    )
    assert exact[0].scale == Decimal("1.25")


def kcal(value: int) -> NutrientTotals:
    return NutrientTotals(
        kcal=Decimal(value), protein_g=Decimal(0), fat_g=Decimal(0), carb_g=Decimal(0)
    )


def test_a_day_short_of_its_target_moves_the_meals_that_can_still_grow(
    settings: Settings,
) -> None:
    # Targets for 2,000 kcal: breakfast 500, lunch 600, dinner 700; the day is 1,800.
    per_serving = {"porridge": kcal(400), "soup": kcal(150), "stew": kcal(200)}
    meals = [
        PlannedMeal(day=1, slot="breakfast", recipe_id="porridge", scale=Decimal(1)),
        PlannedMeal(day=1, slot="lunch", recipe_id="soup", scale=Decimal(1)),
        PlannedMeal(day=1, slot="dinner", recipe_id="stew", scale=Decimal(1)),
    ]
    scaled = portion(meals, profile(), per_serving, settings.planning, settings.nutrition)
    # On their own, 1.25 + 2.0 (capped) + 2.0 (capped) gives 1,200 kcal: a third short. Only
    # breakfast can still grow, and it grows to the cap.
    assert [meal.scale for meal in scaled] == [Decimal("2.00"), Decimal("2.0"), Decimal("2.0")]


def test_a_day_within_tolerance_keeps_each_meals_own_share(settings: Settings) -> None:
    per_serving = {"eggs": kcal(500), "salad": kcal(600), "fish": kcal(700)}
    meals = [
        PlannedMeal(day=1, slot="breakfast", recipe_id="eggs", scale=Decimal(1)),
        PlannedMeal(day=1, slot="lunch", recipe_id="salad", scale=Decimal(1)),
        PlannedMeal(day=1, slot="dinner", recipe_id="fish", scale=Decimal(1)),
    ]
    scaled = portion(meals, profile(), per_serving, settings.planning, settings.nutrition)
    assert [meal.scale for meal in scaled] == [Decimal("1.00")] * 3


def test_balancing_brings_an_over_target_day_closer_in_quarter_steps(settings: Settings) -> None:
    # Breakfast is held at the 0.5 floor at 1,000 kcal, so the day starts 25% over.
    per_serving = {"feast": kcal(2000), "salad": kcal(600), "fish": kcal(700)}
    meals = [
        PlannedMeal(day=1, slot="breakfast", recipe_id="feast", scale=Decimal(1)),
        PlannedMeal(day=1, slot="lunch", recipe_id="salad", scale=Decimal(1)),
        PlannedMeal(day=1, slot="dinner", recipe_id="fish", scale=Decimal(1)),
    ]
    scaled = portion(meals, profile(), per_serving, settings.planning, settings.nutrition)
    total = sum((meal.scale * per_serving[meal.recipe_id].kcal for meal in scaled), Decimal(0))
    assert abs(total - 1800) <= Decimal(1800) * Decimal("0.1")
    assert all(meal.scale % Decimal("0.25") == 0 for meal in scaled)
    assert scaled[0].scale == Decimal("0.5")


# --- The whole planner ------------------------------------------------------------------


@pytest.fixture(scope="module")
def planner() -> Planner:
    settings = load_settings(root=PROJECT_ROOT, use_env_file=False, mode="offline")
    return build_planner(settings, load_knowledge_graph(DATA / "kg"), RECIPES, INDEX, TABLE)


def test_a_typical_week_is_safe_varied_and_portioned(planner: Planner) -> None:
    proposal = planner.propose(profile(exclusions=frozenset({"spinach"})))
    meals = proposal.plan.slots
    assert len(meals) == 21
    assert len({meal.recipe_id for meal in meals}) == 21
    assert all(meal.slot in RECIPES[meal.recipe_id].meal_types for meal in meals)
    assert not proposal.violations
    assert all(violation.rule == "exclusion" for violation in proposal.rejected)
    assert proposal.plan.totals.kcal > 0


def test_open_questions_stop_planning(planner: Planner) -> None:
    with pytest.raises(ConstraintConflict) as caught:
        planner.propose(profile(ambiguities=("Which nuts?",)))
    assert caught.value.errors == {"ambiguities": ["Which nuts?"]}


@given(
    diet=st.sampled_from(DIETS),
    allergens=st.frozensets(st.sampled_from(ALLERGEN_CLASSES), max_size=3),
    days=st.integers(min_value=1, max_value=7),
)
def test_no_proposed_week_ever_contains_a_forbidden_ingredient(
    planner: Planner, diet: str, allergens: frozenset[str], days: int
) -> None:
    try:
        proposal = planner.propose(
            profile(diet=diet, allergens=allergens, meal_slots={"lunch": days, "dinner": days})
        )
    except (InfeasiblePlan, ConstraintConflict):
        return
    assert not proposal.violations
    rejected_ids = {violation.recipe_id for violation in proposal.rejected}
    assert not rejected_ids & {meal.recipe_id for meal in proposal.plan.slots}


def test_the_committed_index_lists_every_library_recipe() -> None:
    assert set(INDEX.manifest.recipe_ids) == set(RECIPES)
    assert Path(DATA / "index").is_dir()


# --- Revisions: fixed, skipped and wished meals; energy shifts ---------------------------


def test_fixed_meals_stay_put_skipped_ones_vanish_and_fixed_recipes_are_not_reused() -> None:
    candidates: dict[MealType, list[ScoredRecipe]] = {
        "dinner": scored(("a", 0.9), ("b", 0.8), ("c", 0.7), ("d", 0.6))
    }
    meals = select_week(
        candidates,
        {"dinner": 4},
        similarity=no_similarity,
        proteins={},
        mmr_lambda=0.7,
        fixed={(2, "dinner"): "a"},
        skipped={(3, "dinner")},
    )
    assert [(meal.day, meal.recipe_id) for meal in meals] == [(1, "b"), (2, "a"), (4, "c")]


def test_a_wished_meal_is_chosen_among_the_matching_candidates() -> None:
    candidates: dict[MealType, list[ScoredRecipe]] = {"dinner": scored(("a", 0.9), ("b", 0.5))}
    meals = select_week(
        candidates,
        {"dinner": 1},
        similarity=no_similarity,
        proteins={},
        mmr_lambda=0.7,
        wishes={(1, "dinner"): {"b"}},
    )
    assert [meal.recipe_id for meal in meals] == ["b"]
    unmatched = select_week(
        candidates,
        {"dinner": 1},
        similarity=no_similarity,
        proteins={},
        mmr_lambda=0.7,
        wishes={(1, "dinner"): set()},
    )
    assert [meal.recipe_id for meal in unmatched] == ["a"]


def test_a_shifted_meal_is_portioned_and_checked_against_its_shifted_target(
    settings: Settings,
) -> None:
    meals = [PlannedMeal(day=1, slot="dinner", recipe_id="stew", scale=Decimal(1))]
    lighter: dict[tuple[int, MealType], Decimal] = {(1, "dinner"): Decimal("0.75")}
    plain = portion(meals, profile(), {"stew": kcal(700)}, settings.planning, settings.nutrition)
    shifted = portion(
        meals, profile(), {"stew": kcal(700)}, settings.planning, settings.nutrition, lighter
    )
    assert plain[0].scale == Decimal("1.00")
    assert shifted[0].scale == Decimal("0.75")
    check = check_plan(shifted, profile(), {"stew": kcal(700)}, settings.nutrition, lighter)
    assert check.days[0].target_kcal == Decimal("525.0")
    assert check.within_tolerance
    assert not check_plan(
        plain, profile(), {"stew": kcal(700)}, settings.nutrition, lighter
    ).within_tolerance


def test_a_revised_week_keeps_fixed_and_locked_meals_and_never_reuses_rejected_ones(
    planner: Planner,
) -> None:
    client = profile(meal_slots={"dinner": 7})
    first = planner.propose(client).plan.slots
    kept = first[2]
    rejected = first[0].recipe_id
    edits = PlanEdits(
        fixed=(kept,),
        locked=frozenset({MealRef(day=kept.day, slot=kept.slot)}),
        skipped=frozenset({MealRef(day=7, slot="dinner")}),
        rejected=frozenset({rejected}),
    )
    revised = planner.propose(client, edits)
    meals = {(meal.day, meal.slot): meal.recipe_id for meal in revised.plan.slots}
    assert meals[(kept.day, kept.slot)] == kept.recipe_id
    assert (7, "dinner") not in meals
    assert rejected not in meals.values()
    assert not revised.violations


def test_a_wish_for_an_ingredient_family_is_met_when_a_safe_recipe_has_it(
    planner: Planner,
) -> None:
    client = profile(meal_slots={"dinner": 3})
    edits = PlanEdits(wishes=(MealWish(day=2, slot="dinner", ingredients=frozenset({"fish"})),))
    revised = planner.propose(client, edits)
    [wished] = [meal for meal in revised.plan.slots if meal.day == 2]
    fish = {"salmon", "tuna", "cod", "tilapia", "halibut", "sardine", "anchovy", "fish"}
    assert {line.kg_id for line in RECIPES[wished.recipe_id].ingredients} & fish


def test_a_variant_with_a_forbidden_ingredient_still_fails_the_final_check(
    planner: Planner,
) -> None:
    client = profile(meal_slots={"dinner": 2}, allergens=frozenset({"egg"}))
    base = RECIPES["black-bean-soup"]
    egg = IngredientLine(
        raw="1 piece egg", name="egg", quantity=Decimal(1), unit="piece", kg_id="egg"
    )
    variant = base.model_copy(
        update={"id": f"{base.id}_with_egg", "ingredients": (*base.ingredients, egg)}
    )
    # Locked, so repair cannot swap it out before the final check sees it.
    edits = PlanEdits(
        fixed=(PlannedMeal(day=1, slot="dinner", recipe_id=variant.id, scale=Decimal(1)),),
        locked=frozenset({MealRef(day=1, slot="dinner")}),
        variants=(variant,),
    )
    revised = planner.propose(client, edits)
    assert {violation.recipe_id for violation in revised.violations} == {variant.id}


@given(
    rejected=st.frozensets(st.sampled_from(sorted(RECIPES)), max_size=15),
    skipped=st.frozensets(st.integers(min_value=1, max_value=7), max_size=3),
    allergens=st.frozensets(st.sampled_from(ALLERGEN_CLASSES), max_size=2),
)
def test_no_revised_week_contains_a_forbidden_or_rejected_recipe(
    planner: Planner,
    rejected: frozenset[str],
    skipped: frozenset[int],
    allergens: frozenset[str],
) -> None:
    edits = PlanEdits(
        rejected=rejected, skipped=frozenset(MealRef(day=day, slot="dinner") for day in skipped)
    )
    try:
        proposal = planner.propose(
            profile(allergens=allergens, meal_slots={"lunch": 3, "dinner": 7}), edits
        )
    except (InfeasiblePlan, ConstraintConflict):
        return
    assert not proposal.violations
    planned = {meal.recipe_id for meal in proposal.plan.slots}
    assert not planned & rejected
    assert not {(meal.day, meal.slot) for meal in proposal.plan.slots} & {
        (day, "dinner") for day in skipped
    }
