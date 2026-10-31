# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Scoring judges any system's week against the gold profile, and metrics aggregate fairly."""

from decimal import Decimal

import pytest

from nutricart.config import Settings
from nutricart.domain.models import (
    BaselineIngredient,
    BaselineItem,
    BaselineMeal,
    BaselinePlan,
    ClientProfile,
    ConversationResult,
    FieldCounts,
    GoldProfile,
    NoteResult,
    PlannedMeal,
)
from nutricart.evaluation.metrics import run_metrics
from nutricart.evaluation.scoring import Scorer, profile_counts, supports
from nutricart.kg.loader import load_knowledge_graph
from nutricart.kg.reasoner import KnowledgeGraphChecker
from nutricart.nutrition.table import NUTRITION_FILE, load_nutrition_table
from nutricart.recipes.library import RECIPES_FILE, load_recipes
from tests.conftest import PROJECT_ROOT

DATA = PROJECT_ROOT / "data"
KG = load_knowledge_graph(DATA / "kg")
TABLE = load_nutrition_table(DATA / NUTRITION_FILE)
RECIPES = {recipe.id: recipe for recipe in load_recipes(DATA / RECIPES_FILE)}
GOLD = ClientProfile(
    servings=1,
    kcal_per_day=2000,
    diet="omnivore",
    allergens=frozenset({"peanut"}),
    meal_slots={"dinner": 7},
)


@pytest.fixture
def scorer(settings: Settings) -> Scorer:
    return Scorer(KG, TABLE, settings.nutrition, settings.shopping)


def week(recipe_id: str) -> list[PlannedMeal]:
    return [
        PlannedMeal(day=day, slot="dinner", recipe_id=recipe_id, scale=Decimal(1))
        for day in range(1, 8)
    ]


def foods(scorer: Scorer, recipe_id: str) -> set[str]:
    return {scorer.food(line) for line in RECIPES[recipe_id].ingredients}


def peanut_recipe() -> str:
    peanuts = {"peanut", "peanut_butter"}
    return next(
        rid
        for rid, recipe in RECIPES.items()
        if {line.kg_id for line in recipe.ingredients} & peanuts
    )


def test_a_week_breaking_the_gold_allergy_is_unsafe(scorer: Scorer) -> None:
    rid = peanut_recipe()
    score = scorer.week(week(rid), RECIPES, GOLD, foods(scorer, rid))
    assert not score.safe
    assert score.verifiable
    assert not score.success
    assert {violation.rule for violation in score.violations} == {"allergen"}


def test_missing_meals_and_list_lines_fail_completeness(scorer: Scorer) -> None:
    rid = next(rid for rid in RECIPES if "dinner" in RECIPES[rid].meal_types)
    score = scorer.week(week(rid)[:5], RECIPES, GOLD, set())
    assert not score.slots_complete
    assert not score.list_complete


def test_foods_no_list_buys_are_not_required(scorer: Scorer, settings: Settings) -> None:
    rid = next(
        rid
        for rid, recipe in RECIPES.items()
        if any(line.kg_id in settings.shopping.not_bought for line in recipe.ingredients)
    )
    bought = foods(scorer, rid) - set(settings.shopping.not_bought)
    assert scorer.week(week(rid), RECIPES, GOLD, bought).list_complete


def baseline_plan(*ingredients: tuple[str, int], question: str | None = None) -> BaselinePlan:
    meals = tuple(
        BaselineMeal(
            day=day,
            slot="dinner",
            title="Dinner",
            ingredients=tuple(BaselineIngredient(name=n, grams=g) for n, g in ingredients),
        )
        for day in range(1, 8)
    )
    items = tuple(BaselineItem(name=n, grams=g * 7) for n, g in ingredients)
    return BaselinePlan(question=question, meals=meals, shopping_list=items)


def test_the_baseline_is_checked_by_the_same_graph(scorer: Scorer) -> None:
    score = scorer.baseline(baseline_plan(("peanut butter", 40), ("rice", 150)), GOLD)
    assert not score.safe
    assert score.slots_complete
    assert score.list_complete


def test_a_food_the_graph_does_not_know_is_unverifiable(scorer: Scorer) -> None:
    score = scorer.baseline(baseline_plan(("dragonfruit jam", 40)), GOLD)
    assert score.safe
    assert not score.verifiable
    assert score.within_tolerance is None
    assert not score.success


def test_a_baseline_week_of_known_foods_gets_its_nutrition_scored(scorer: Scorer) -> None:
    known = [kg_id for kg_id in sorted(TABLE) if KG.resolve(kg_id.replace("_", " ")) == kg_id]
    score = scorer.baseline(baseline_plan((known[0].replace("_", " "), 100)), GOLD)
    assert score.within_tolerance is not None


def test_profile_counts_compare_facts_field_by_field() -> None:
    parsed = GOLD.model_copy(update={"allergens": frozenset({"peanut", "milk"}), "servings": 2})
    counts = profile_counts(parsed, GoldProfile(note_id="dev-001", profile=GOLD))
    assert counts["allergens"] == FieldCounts(correct=1, predicted=2, gold=1)
    assert counts["servings"] == FieldCounts(correct=0, predicted=1, gold=1)
    assert counts["diet"] == FieldCounts(correct=1, predicted=1, gold=1)
    asked = profile_counts(None, GoldProfile(note_id="dev-001", profile=GOLD))
    assert asked["kcal_per_day"] == FieldCounts(correct=0, predicted=0, gold=1)


def result(note_id: str, attempt: int = 1, **fields: object) -> NoteResult:
    values: dict[str, object] = {
        "note_id": note_id,
        "attempt": attempt,
        "expected": "plan",
        "outcome": "planned",
        "success": True,
        "safe": True,
        "verifiable": True,
        "within_tolerance": True,
        "slots_complete": True,
        "list_complete": True,
        "latency_ms": 100.0,
        "cost_usd": Decimal("0.001"),
    }
    return NoteResult.model_validate(values | fields)


def test_metrics_count_unsafe_plans_and_pass_k() -> None:
    notes = [
        result("dev-001"),
        result("dev-001", attempt=2, success=False, safe=False),
        result("dev-002"),
        result("dev-002", attempt=2),
        result(
            "dev-003",
            expected="ask",
            outcome="asked",
            latency_ms=300.0,
            safe=None,
            verifiable=None,
            within_tolerance=None,
            slots_complete=None,
            list_complete=None,
        ),
        result(
            "dev-003",
            attempt=2,
            expected="ask",
            outcome="asked",
            latency_ms=300.0,
            safe=None,
            verifiable=None,
            within_tolerance=None,
            slots_complete=None,
            list_complete=None,
        ),
    ]
    metrics = run_metrics(notes, [], attempts=2)
    assert metrics.notes == 3
    assert metrics.outcomes == {"planned": 4, "asked": 2}
    assert metrics.task_success == pytest.approx(5 / 6)
    assert metrics.pass_k == pytest.approx(2 / 3)
    assert (metrics.plans, metrics.unsafe_plans) == (4, 1)
    assert metrics.safe_plan_rate == pytest.approx(3 / 4)
    assert metrics.latency_p50_ms == 100.0
    assert metrics.latency_p95_ms == 300.0
    assert metrics.cost_per_note_usd == Decimal("0.001")
    assert metrics.parser_f1 is None


def test_conversation_metrics_skip_conversations_that_were_not_played() -> None:
    played = ConversationResult(
        conversation_id="cv-001",
        note_id="dev-038",
        recorded=True,
        success=True,
        turns=4,
        expectations=3,
        scopes=4,
        actions_to_approval=7,
    )
    missing = ConversationResult(conversation_id="cv-002", note_id="dev-001", recorded=False)
    metrics = run_metrics([result("dev-001")], [played, missing], attempts=1)
    assert (metrics.conversations, metrics.conversations_not_recorded) == (2, 1)
    assert metrics.conversation_success == 1.0
    assert metrics.ask_or_act_accuracy == 0.75
    assert metrics.scope_accuracy == 1.0
    assert metrics.actions_to_approval == 7.0


def test_a_note_is_supported_only_when_the_library_covers_its_meals() -> None:
    checker = KnowledgeGraphChecker(KG)
    library = tuple(RECIPES.values())
    assert supports(GOLD, library, checker, {"dinner": 10})
    assert not supports(GOLD, library, checker, {"dinner": len(library) + 1})
    # A meal the note does not plan needs no recipes.
    assert supports(GOLD, library, checker, {"breakfast": len(library) + 1, "dinner": 1})


def test_repair_success_counts_only_weeks_that_needed_repair() -> None:
    notes = [
        result("dev-001", repair_needed=True, repaired=True),
        result("dev-002", repair_needed=True, repaired=False),
        result("dev-003"),
    ]
    metrics = run_metrics(notes, [], attempts=1)
    assert metrics.repairs_needed == 2
    assert metrics.repair_success_rate == 0.5
    assert run_metrics([result("dev-001")], [], attempts=1).repair_success_rate is None
