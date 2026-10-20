# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The agent's parts: decisions become checked actions, patterns, flags, versions and notes."""

import json
from datetime import date
from decimal import Decimal
from typing import Any, get_args

import pytest

from nutricart.agent.actions import ActionError, to_action
from nutricart.agent.feedback import rejection_pattern
from nutricart.agent.session import SessionStore, note_with_changes, plan_diff
from nutricart.domain.errors import NotFound
from nutricart.domain.models import (
    AgentDecision,
    AgentStep,
    ClientProfile,
    MealPlan,
    NutrientTotals,
    PlanAction,
    PlannedMeal,
    PlanResult,
    RevisionAction,
    SetEnergy,
    SkipMeal,
    SwapRecipe,
)
from nutricart.kg.loader import load_knowledge_graph
from nutricart.nutrition.table import NUTRITION_FILE, load_nutrition_table
from nutricart.planner.selector import main_protein
from nutricart.recipes.library import RECIPES_FILE, load_recipes
from tests.conftest import PROJECT_ROOT

DATA = PROJECT_ROOT / "data"
KG = load_knowledge_graph(DATA / "kg")
RECIPES = {recipe.id: recipe for recipe in load_recipes(DATA / RECIPES_FILE)}
TABLE = load_nutrition_table(DATA / NUTRITION_FILE)
TRACE = "0" * 32


def decision(action: str, **fields: Any) -> AgentDecision:
    values: dict[str, Any] = dict.fromkeys(
        ("day", "slot", "food", "diet", "direction", "restriction", "text")
    )
    return AgentDecision.model_validate({"action": action, **values, **fields})


def test_the_action_set_is_the_one_the_scripts_use() -> None:
    kinds = {
        member.__args__[0]
        for member in (
            arg.model_fields["kind"].annotation for arg in get_args(get_args(PlanAction)[0])
        )
    }
    assert kinds == set(get_args(RevisionAction))
    assert set(get_args(AgentStep)) == kinds | {"reply"}


@pytest.mark.parametrize(
    ("step", "fields", "expected"),
    [
        (
            "swap_recipe",
            {"day": 5, "slot": "dinner", "text": "quicker"},
            SwapRecipe(day=5, slot="dinner", request="quicker"),
        ),
        ("skip_meal", {"day": 6}, SkipMeal(day=6)),
        ("set_energy", {"day": 2, "direction": "lower"}, SetEnergy(day=2, direction="lower")),
        ("set_energy", {"direction": "balance"}, SetEnergy(direction="balance")),
    ],
)
def test_a_decision_becomes_its_typed_action(
    step: str, fields: dict[str, Any], expected: PlanAction
) -> None:
    assert to_action(decision(step, **fields)) == expected


@pytest.mark.parametrize(
    ("step", "fields", "problem"),
    [
        ("swap_recipe", {"slot": "dinner"}, "needs day"),
        ("remove_ingredient", {"day": 1, "slot": "dinner"}, "needs food"),
        ("swap_recipe", {"day": 9, "slot": "dinner"}, "not valid"),
        ("set_energy", {"direction": "balance", "day": 2}, "not valid"),
        ("explain", {"day": 2}, "not valid"),
        ("relax", {"restriction": "allergen"}, "needs food"),
        ("reply", {"text": "Done."}, "not an action"),
    ],
)
def test_an_incomplete_or_invalid_decision_is_explained_not_run(
    step: str, fields: dict[str, Any], problem: str
) -> None:
    with pytest.raises(ActionError, match=problem):
        to_action(decision(step, **fields))


def test_the_decision_schema_is_strict_and_flat() -> None:
    from nutricart.domain.llm_schema import strict_json_schema

    schema = strict_json_schema(AgentDecision)
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == set(AgentDecision.model_fields)  # type: ignore[arg-type]
    assert "$defs" not in json.dumps(schema)


def proteins(recipe_id: str) -> str | None:
    return main_protein(RECIPES[recipe_id], TABLE)


def test_three_rejected_fish_dishes_raise_the_fish_question() -> None:
    rejected = ["teriyaki-salmon", "baked-cod-potatoes", "seared-tuna-potatoes"]
    assert {proteins(item) for item in rejected} == {"salmon", "cod", "tuna"}
    question = rejection_pattern(
        rejected, proteins=proteins, kg=KG, threshold=3, forbidden=(), asked=()
    )
    assert question is not None
    assert question.food == "fish"
    assert question.question.endswith("Exclude fish?")
    assert set(question.recipes) == set(rejected)


def test_a_pattern_is_not_suggested_when_forbidden_asked_or_too_rare() -> None:
    rejected = ["teriyaki-salmon", "baked-cod-potatoes", "seared-tuna-potatoes"]
    common = {"proteins": proteins, "kg": KG}
    assert rejection_pattern(rejected[:2], threshold=3, forbidden=(), asked=(), **common) is None  # type: ignore[arg-type]
    assert rejection_pattern(rejected, threshold=3, forbidden={"fish"}, asked=(), **common) is None  # type: ignore[arg-type]
    assert rejection_pattern(rejected, threshold=3, forbidden=(), asked={"fish"}, **common) is None  # type: ignore[arg-type]


def test_the_most_specific_shared_food_is_suggested() -> None:
    salmon = [r for r in RECIPES if proteins(r) == "salmon"]
    assert len(salmon) >= 3
    question = rejection_pattern(
        salmon[:3], proteins=proteins, kg=KG, threshold=3, forbidden=(), asked=()
    )
    assert question is not None
    assert question.food == "salmon"


def profile() -> ClientProfile:
    return ClientProfile(servings=1, kcal_per_day=1800, diet="omnivore", meal_slots={"dinner": 2})


def result(*recipes: str) -> PlanResult:
    totals = NutrientTotals(
        kcal=Decimal(600), protein_g=Decimal(30), fat_g=Decimal(20), carb_g=Decimal(60)
    )
    return PlanResult(
        status="needs_clarification",
        trace_id=TRACE,
        profile=profile(),
        plan=MealPlan(
            slots=tuple(
                PlannedMeal(day=day, slot="dinner", recipe_id=recipe_id, scale=Decimal(1))
                for day, recipe_id in enumerate(recipes, start=1)
            ),
            totals=totals,
        ),
        clarification="For the test.",
    )


def test_a_diff_lists_changed_meals_only() -> None:
    diff = plan_diff(result("a", "b"), result("a", "c"))
    assert [(change.day, change.before, change.after) for change in diff.meals] == [(2, "b", "c")]


def test_the_store_drops_the_oldest_session_beyond_its_capacity() -> None:
    names = iter(f"{n:032x}" for n in range(1, 10))
    store = SessionStore(2, new_id=lambda: next(names))
    first = store.create("note", result("a", "b"))
    second = store.create("note", result("a", "b"))
    store.get(first.id)
    third = store.create(None, result("a", "b"))
    with pytest.raises(NotFound):
        store.get(second.id)
    assert store.get(first.id) is first
    assert store.get(third.id) is third


def test_add_to_note_appends_changes_and_open_loosenings() -> None:
    store = SessionStore(1)
    session = store.create("F 40, peanut allergy.", result("a", "b"))
    session.changes.append("Excluded salmon.")
    text = note_with_changes(session, today=date(2026, 10, 19))
    assert text == (
        "F 40, peanut allergy.\n\nRevisions agreed with NutriCart on 2026-10-19:\n"
        "- Excluded salmon.\n"
    )
