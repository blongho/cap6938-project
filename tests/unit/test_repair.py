# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The repair loop swaps meals towards the targets, within its rounds, and only safely."""

from decimal import Decimal

from nutricart.config import Settings
from nutricart.domain.models import ClientProfile, MacroTargets, NutrientTotals, PlannedMeal
from nutricart.nutrition.verifier import check_plan
from nutricart.planner.portions import portion
from nutricart.planner.repair import RepairContext, distance, repair


def nutrients(kcal: int, protein: int = 0) -> NutrientTotals:
    return NutrientTotals(
        kcal=Decimal(kcal), protein_g=Decimal(protein), fat_g=Decimal(0), carb_g=Decimal(0)
    )


def dinners_only(**changes: object) -> ClientProfile:
    values: dict[str, object] = {
        "servings": 1,
        "kcal_per_day": 2000,
        "diet": "omnivore",
        "meal_slots": {"dinner": 2},
    }
    return ClientProfile.model_validate(values | changes)


def context(
    settings: Settings,
    profile: ClientProfile,
    per_serving: dict[str, NutrientTotals],
    *,
    rounds: int = 2,
    proteins: dict[str, str | None] | None = None,
) -> RepairContext:
    return RepairContext(
        profile=profile,
        per_serving=per_serving,
        planning=settings.planning.model_copy(update={"repair_rounds": rounds}),
        nutrition=settings.nutrition,
        shifts={},
        proteins=(proteins or {}).get,
    )


def week(settings: Settings, ctx: RepairContext, *recipe_ids: str) -> tuple[PlannedMeal, ...]:
    meals = [
        PlannedMeal(day=day, slot="dinner", recipe_id=recipe_id, scale=Decimal(1))
        for day, recipe_id in enumerate(recipe_ids, start=1)
    ]
    return portion(meals, ctx.profile, ctx.per_serving, ctx.planning, ctx.nutrition)


def test_a_day_too_light_even_at_the_largest_portion_gets_a_heavier_recipe(
    settings: Settings,
) -> None:
    # Dinner target 700 kcal. "broth" reaches only 300 at two servings.
    per_serving = {"stew": nutrients(700), "broth": nutrients(150), "curry": nutrients(650)}
    ctx = context(settings, dinners_only(), per_serving)
    meals = week(settings, ctx, "stew", "broth")
    assert check_plan(meals, ctx.profile, per_serving, settings.nutrition).deviations
    repaired = repair(meals, {"dinner": ["stew", "broth", "curry"]}, set(), ctx)
    assert [meal.recipe_id for meal in repaired.meals] == ["stew", "curry"]
    assert repaired.rounds == 1
    assert not check_plan(repaired.meals, ctx.profile, per_serving, settings.nutrition).deviations
    assert repaired.needed


def test_a_week_already_within_its_targets_did_not_need_repair(settings: Settings) -> None:
    per_serving = {"stew": nutrients(700), "curry": nutrients(650)}
    ctx = context(settings, dinners_only(), per_serving)
    meals = week(settings, ctx, "stew", "curry")
    repaired = repair(meals, {"dinner": ["stew", "curry"]}, set(), ctx)
    assert (repaired.needed, repaired.rounds) == (False, 0)


def test_locked_meals_and_recipes_already_in_the_week_are_never_used(settings: Settings) -> None:
    per_serving = {"broth": nutrients(150), "stew": nutrients(700)}
    ctx = context(settings, dinners_only(), per_serving)
    meals = week(settings, ctx, "stew", "broth")
    locked = repair(meals, {"dinner": ["stew", "broth"]}, {(2, "dinner")}, ctx)
    assert locked.meals == meals
    assert locked.rounds == 0
    # The only heavier candidate is already planned on day 1, so nothing can change.
    stuck = repair(meals, {"dinner": ["stew", "broth"]}, set(), ctx)
    assert stuck.meals == meals
    # It still needed repair: the week counts as a repair that failed.
    assert stuck.needed


def test_no_rounds_means_no_repair(settings: Settings) -> None:
    per_serving = {"stew": nutrients(700), "broth": nutrients(150), "curry": nutrients(650)}
    ctx = context(settings, dinners_only(), per_serving, rounds=0)
    meals = week(settings, ctx, "stew", "broth")
    assert repair(meals, {"dinner": ["curry"]}, set(), ctx).meals == meals


def test_a_swap_keeps_the_main_protein_varied_from_the_next_day(settings: Settings) -> None:
    per_serving = {
        "stew": nutrients(700),
        "broth": nutrients(150),
        "chicken-a": nutrients(700),
        "chicken-b": nutrients(680),
        "beans": nutrients(600),
    }
    proteins: dict[str, str | None] = {"chicken-a": "chicken", "chicken-b": "chicken"}
    ctx = context(settings, dinners_only(meal_slots={"dinner": 3}), per_serving, proteins=proteins)
    meals = week(settings, ctx, "chicken-a", "broth", "stew")
    repaired = repair(meals, {"dinner": ["chicken-b", "beans"]}, set(), ctx)
    assert repaired.meals[1].recipe_id == "beans"


def test_a_week_short_of_protein_takes_several_swaps_in_one_round(settings: Settings) -> None:
    profile = dinners_only(
        kcal_per_day=2000,
        meal_slots={"dinner": 4},
        macro_targets=MacroTargets(protein_pct=30, fat_pct=0, carb_pct=70),
    )
    per_serving = {
        **{f"pasta-{i}": nutrients(700, protein=10) for i in range(4)},
        **{f"fish-{i}": nutrients(700, protein=60) for i in range(4)},
    }
    ctx = context(settings, profile, per_serving)
    meals = week(settings, ctx, "pasta-0", "pasta-1", "pasta-2", "pasta-3")
    before = distance(check_plan(meals, profile, per_serving, settings.nutrition))
    repaired = repair(meals, {"dinner": [f"fish-{i}" for i in range(4)]}, set(), ctx)
    after = distance(check_plan(repaired.meals, profile, per_serving, settings.nutrition))
    assert after < before
    assert sum(meal.recipe_id.startswith("fish") for meal in repaired.meals) >= 2
