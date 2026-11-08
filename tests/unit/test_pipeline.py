# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Every way a planning request can end is a status, and only a checked week is ``ok``."""

from collections.abc import Callable, Sequence
from decimal import Decimal

import pytest

from nutricart.config import Settings
from nutricart.domain import errors
from nutricart.domain.models import (
    ClarifyingAnswer,
    ClientProfile,
    CommerceResult,
    Deviation,
    MealPlan,
    MealProposal,
    NutrientTotals,
    PlanEdits,
    PlannedMeal,
    ProductMatch,
    ShoppingList,
    Violation,
)
from nutricart.nutrition.table import NUTRITION_FILE, load_nutrition_table
from nutricart.pipeline import Pipeline
from nutricart.recipes.library import RECIPES_FILE, load_recipes
from tests.conftest import PROJECT_ROOT

RECIPES = {recipe.id: recipe for recipe in load_recipes(PROJECT_ROOT / "data" / RECIPES_FILE)}
TABLE = load_nutrition_table(PROJECT_ROOT / "data" / NUTRITION_FILE)
TRACE_ID = "0" * 32
PROFILE = ClientProfile(servings=2, kcal_per_day=2000, diet="omnivore", meal_slots={"dinner": 1})
TOTALS = NutrientTotals(
    kcal=Decimal(700), protein_g=Decimal(30), fat_g=Decimal(20), carb_g=Decimal(80)
)
RECIPE_ID = next(iter(RECIPES))
WEEK = MealPlan(
    slots=(PlannedMeal(day=1, slot="dinner", recipe_id=RECIPE_ID, scale=Decimal(1)),),
    totals=TOTALS,
)
CHECKED = MealProposal(profile=PROFILE, plan=WEEK)


def known_profile(_: str, __: Sequence[ClarifyingAnswer] = ()) -> ClientProfile:
    return PROFILE


class Planner:
    def __init__(self, outcome: MealProposal | Exception) -> None:
        self._outcome = outcome

    def propose(self, profile: ClientProfile, edits: PlanEdits | None = None) -> MealProposal:
        if isinstance(self._outcome, Exception):
            raise self._outcome
        return self._outcome


class Matcher:
    def __init__(self, failure: Exception | None = None) -> None:
        self._failure = failure

    def match(
        self, shopping_list: ShoppingList, *, reuse: CommerceResult | None = None
    ) -> CommerceResult:
        if self._failure is not None:
            raise self._failure
        return CommerceResult(
            provider="test",
            matches=tuple(ProductMatch(item=item, matched=False) for item in shopping_list.items),
            idempotency_key="a" * 32,
        )


def pipeline(
    settings: Settings,
    *,
    planned: MealProposal | Exception = CHECKED,
    matcher: Matcher | None = None,
    parse: Callable[[str, Sequence[ClarifyingAnswer]], ClientProfile] = known_profile,
) -> Pipeline:
    return Pipeline(
        parse=parse,
        planner=Planner(planned),
        recipes=RECIPES,
        table=TABLE,
        name_of=lambda kg_id: kg_id.replace("_", " "),
        matcher=matcher,
        settings=settings,
    )


def raising(error: Exception) -> Callable[[str, Sequence[ClarifyingAnswer]], ClientProfile]:
    def parse(_: str, __: Sequence[ClarifyingAnswer] = ()) -> ClientProfile:
        raise error

    return parse


def test_a_checked_week_is_ok_with_its_list_and_matches(settings: Settings) -> None:
    result = pipeline(settings, matcher=Matcher()).run("note", trace_id=TRACE_ID)
    assert result.status == "ok"
    assert result.shopping_list is not None
    assert result.commerce is not None
    assert len(result.commerce.matches) == len(result.shopping_list.items)
    assert result.warnings == ()


def test_an_unreadable_note_asks_for_what_it_lacks(settings: Settings) -> None:
    error = errors.ParseError("Missing facts.", errors={"kcal_per_day": ["No target."]})
    result = pipeline(settings, parse=raising(error)).run("note", trace_id=TRACE_ID)
    assert result.status == "needs_clarification"
    assert result.clarification == "Missing facts."
    assert result.details == ("No target.",)


def test_questions_stop_after_the_configured_rounds(settings: Settings) -> None:
    error = errors.ParseError("Missing facts.", errors={"kcal_per_day": ["No target."]})
    rounds = settings.intake.max_clarification_rounds
    answers = [ClarifyingAnswer(question="Target?", answer="Not sure.")] * rounds
    asking = pipeline(settings, parse=raising(error))

    result = asking.run("note", trace_id=TRACE_ID, answers=answers[:-1])
    assert result.status == "needs_clarification"

    result = asking.run("note", trace_id=TRACE_ID, answers=answers)
    assert result.status == "error"
    assert result.error_code == errors.ErrorCode.PARSE_FAILED
    assert result.details[0].startswith(f"The note still lacks what the plan needs after {rounds}")
    assert result.details[1:] == ("No target.",)


def test_open_questions_ask_before_planning(settings: Settings) -> None:
    profile = PROFILE.model_copy(update={"ambiguities": ("Which nuts?",)})
    planned = errors.ConstraintConflict("Answer first.", errors={"ambiguities": ["Which nuts?"]})
    result = pipeline(settings, planned=planned).run_for(profile, trace_id=TRACE_ID)
    assert result.status == "needs_clarification"
    assert result.details == ("Which nuts?",)
    assert result.profile == profile


def test_too_few_safe_recipes_is_infeasible_with_the_reason(settings: Settings) -> None:
    planned = errors.InfeasiblePlan("Too few.", errors={"dinner": ["Only 2 safe dinners."]})
    result = pipeline(settings, planned=planned).run("note", trace_id=TRACE_ID)
    assert result.status == "infeasible"
    assert result.details == ("Too few.", "Only 2 safe dinners.")
    assert result.shopping_list is None


def test_a_week_outside_the_targets_is_never_ok(settings: Settings) -> None:
    off = WEEK.model_copy(
        update={
            "deviations": (
                Deviation(
                    scope="day 5", nutrient="kcal", target=Decimal(1620), actual=Decimal(1439)
                ),
            )
        }
    )
    result = pipeline(settings, planned=MealProposal(profile=PROFILE, plan=off)).run(
        "note", trace_id=TRACE_ID
    )
    assert result.status == "infeasible"
    assert result.error_code is errors.ErrorCode.INFEASIBLE_PLAN
    assert result.details[1] == "Day 5: energy 1439 kcal against a target of 1620 kcal (-11%)."
    assert result.plan == off
    assert result.shopping_list is None


def test_a_forbidden_ingredient_in_the_final_check_withholds_the_plan(settings: Settings) -> None:
    violation = Violation(
        recipe_id=RECIPE_ID, ingredient="whey", rule="allergen", kg_path=("whey", "milk")
    )
    planned = MealProposal(profile=PROFILE, plan=WEEK, violations=(violation,))
    result = pipeline(settings, planned=planned, matcher=Matcher()).run("note", trace_id=TRACE_ID)
    assert result.status == "error"
    assert result.violations == (violation,)
    assert result.plan is None
    assert result.commerce is None


def test_a_failed_model_is_an_error_with_its_code(settings: Settings) -> None:
    result = pipeline(settings, parse=raising(errors.ExternalTimeout("llm"))).run(
        "note", trace_id=TRACE_ID
    )
    assert result.status == "error"
    assert result.error_code is errors.ErrorCode.EXTERNAL_TIMEOUT


def test_an_invalid_note_is_the_callers_to_fix(settings: Settings) -> None:
    with pytest.raises(errors.InvalidInput):
        pipeline(settings, parse=raising(errors.InvalidInput())).run("", trace_id=TRACE_ID)


@pytest.mark.parametrize(
    ("failure", "warning"),
    [
        (errors.ExternalUnavailable("commerce"), "Store matching is unavailable right now"),
        (errors.CacheMiss("commerce"), "Offline mode has no store products"),
        (
            errors.ConfigError(errors={"KROGER_CLIENT_ID": ["x"], "KROGER_CLIENT_SECRET": ["x"]}),
            "KROGER_CLIENT_ID, KROGER_CLIENT_SECRET.",
        ),
    ],
)
def test_a_store_failure_degrades_to_the_list_alone(
    settings: Settings, failure: Exception, warning: str
) -> None:
    result = pipeline(settings, matcher=Matcher(failure)).run("note", trace_id=TRACE_ID)
    assert result.status == "ok"
    assert result.shopping_list is not None
    assert result.commerce is None
    [message] = result.warnings
    assert warning in message


def test_store_matching_turned_off_says_so(settings: Settings) -> None:
    result = pipeline(settings, matcher=None).run("note", trace_id=TRACE_ID)
    assert result.status == "ok"
    assert result.commerce is None
    assert result.warnings == ("Store matching is turned off, so the list has no store products.",)


def test_a_very_low_energy_target_is_planned_with_a_warning(settings: Settings) -> None:
    low = PROFILE.model_copy(update={"kcal_per_day": 1000})
    planned = MealProposal(profile=low, plan=WEEK)
    result = pipeline(settings, planned=planned, matcher=Matcher()).run_for(low, trace_id=TRACE_ID)
    assert result.status == "ok"
    [warning] = result.warnings
    assert "1000 kcal a day is below 1200 kcal" in warning


def test_a_usual_energy_target_has_no_energy_warning(settings: Settings) -> None:
    result = pipeline(settings, matcher=Matcher()).run("note", trace_id=TRACE_ID)
    assert not any("kcal a day is below" in warning for warning in result.warnings)
