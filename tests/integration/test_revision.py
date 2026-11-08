# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Revision sessions end to end: the agent acts through tools, and safety stays symbolic.

A scripted model stands in for the language model, so each test fixes the actions and checks
what the tools, planner and safety gate make of them.
"""

import json
import logging
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given
from hypothesis import settings as hypothesis_settings
from hypothesis import strategies as st

from nutricart.agent.loop import OFFLINE
from nutricart.config import Settings, load_settings
from nutricart.domain import errors
from nutricart.domain.errors import InvalidInput, NotFound
from nutricart.domain.models import (
    AddExclusion,
    ClarifyingAnswer,
    ClientProfile,
    Explain,
    LockRecipe,
    MealType,
    PlanAction,
    ProductSearchResult,
    Relax,
    RemoveIngredient,
    SessionView,
    SetDiet,
    SetEnergy,
    SkipMeal,
    StoreLocationId,
    StoreProduct,
    SwapRecipe,
)
from nutricart.kg.loader import load_knowledge_graph
from nutricart.kg.reasoner import KnowledgeGraphChecker
from nutricart.service import NutriCartService
from tests.conftest import PROJECT_ROOT
from tests.support import ScriptedLLM

KG = load_knowledge_graph(PROJECT_ROOT / "data" / "kg")
CHECKER = KnowledgeGraphChecker(KG)
DINNERS = ClientProfile(
    servings=1,
    kcal_per_day=1800,
    diet="omnivore",
    allergens=frozenset({"peanut"}),
    meal_slots={"dinner": 7},
)
WEEK = DINNERS.model_copy(update={"meal_slots": {"breakfast": 7, "lunch": 7, "dinner": 7}})


def say(action: str, **fields: Any) -> str:
    values: dict[str, Any] = dict.fromkeys(
        ("day", "slot", "food", "diet", "direction", "restriction", "text")
    )
    return json.dumps({"action": action, **values, **fields})


def reply(text: str = "Done.") -> str:
    return say("reply", text=text)


def live_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setenv("GROQ_API_KEY", "gsk_test_value_not_a_real_key_0001")
    monkeypatch.setenv("FDC_API_KEY", "fdc-test-value-not-a-real-key-0001")
    monkeypatch.setenv("NUTRICART_CACHE__POLICY", "off")
    monkeypatch.setenv("NUTRICART_CACHE__FIXTURE_FALLBACK", "false")
    monkeypatch.setenv("NUTRICART_RETRY__MAX_ATTEMPTS", "1")
    monkeypatch.setenv("NUTRICART_COMMERCE__ENABLED", "false")
    monkeypatch.setenv("NUTRICART_TRACING__ENABLED", "false")
    monkeypatch.setenv("NUTRICART_PATHS__TRACES_DIR", str(tmp_path / "traces"))
    return load_settings(root=PROJECT_ROOT, use_env_file=False)


@pytest.fixture
def make(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    settings = live_settings(tmp_path, monkeypatch)

    def build(*script: str | Exception) -> tuple[NutriCartService, ScriptedLLM]:
        llm = ScriptedLLM(*script, name="groq")
        return NutriCartService(settings, llm=llm), llm

    return build


def start(service: NutriCartService, profile: ClientProfile = DINNERS) -> SessionView:
    result, view = service.start_session_for(profile)
    assert result.status == "ok"
    return view


def recipes_of(service: NutriCartService, view: SessionView) -> dict[tuple[int, MealType], str]:
    plan = view.current.result.plan
    assert plan is not None
    return {(meal.day, meal.slot): meal.recipe_id for meal in plan.slots}


def contains(service: NutriCartService, view: SessionView, recipe_id: str, kg_id: str) -> bool:
    session = service._sessions.get(view.id)
    recipe = next((v for v in session.edits.variants if v.id == recipe_id), None)
    recipe = recipe or service.recipes[recipe_id]
    family = CHECKER.members(kg_id)
    return any(line.kg_id in family for line in recipe.ingredients)


def test_an_exclusion_applies_at_once_and_replans_only_affected_meals(make: Any) -> None:
    service, llm = make(say("add_exclusion", food="chicken"), reply("No chicken now."))
    view = start(service)
    before = recipes_of(service, view)
    turn = service.revise(view.id, "She won't eat chicken.")
    after = recipes_of(service, turn.session)
    assert turn.reply == "No chicken now."
    assert "chicken" in turn.session.current.result.profile.exclusions
    assert turn.session.current.result.status == "ok"
    assert not any(contains(service, turn.session, rid, "chicken") for rid in after.values())
    unchanged = [ref for ref in before if not contains(service, view, before[ref], "chicken")]
    assert all(after[ref] == before[ref] for ref in unchanged if ref in after)
    assert len(turn.session.versions) == 2
    # The model saw the tool's result before replying.
    assert "add_exclusion(food=chicken) -> applied" in llm.requests[1].messages[1].content


def test_a_loosening_waits_for_the_dietitian_and_only_a_click_applies_it(make: Any) -> None:
    service, _ = make(
        say("relax", restriction="allergen", food="peanuts"),
        reply("That needs your confirmation."),
    )
    view = start(service)
    turn = service.revise(view.id, "She can have peanuts now.")
    [pending] = turn.session.pending
    assert turn.outcomes[0].status == "pending"
    assert turn.session.current.result.profile.allergens == {"peanut"}
    declined = service.resolve(view.id, pending.id, confirm=False)
    assert declined.session.current.result.profile.allergens == {"peanut"}
    assert not declined.session.pending
    with pytest.raises(NotFound):
        service.resolve(view.id, pending.id, confirm=True)


def test_a_confirmed_loosening_changes_the_profile_and_checks_the_week_again(make: Any) -> None:
    service, _ = make(say("relax", restriction="allergen", food="peanut"), reply())
    view = start(service)
    pending = service.revise(view.id, "Peanuts are fine now.").session.pending[0]
    confirmed = service.resolve(view.id, pending.id, confirm=True)
    assert confirmed.session.current.result.profile.allergens == frozenset()
    assert confirmed.session.current.result.status == "ok"
    assert "confirmed by the dietitian" in service.note_with_changes(view.id)


def test_the_turn_budget_ends_a_turn_that_never_replies(make: Any, settings: Settings) -> None:
    budget = settings.agent.max_actions_per_turn
    script = [say("explain", day=day, slot="dinner") for day in range(1, budget + 2)]
    service, llm = make(*script)
    view = start(service)
    turn = service.revise(view.id, "Explain everything.")
    assert len(turn.outcomes) == budget
    assert len(llm.requests) == budget + 1
    assert "Reply now." in llm.requests[-1].messages[1].content


def test_a_single_step_turn_runs_one_decision_and_never_shows_its_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NUTRICART_AGENT__SINGLE_STEP", "true")
    llm = ScriptedLLM(say("lock_recipe", day=1, slot="dinner"), reply(), name="groq")
    service = NutriCartService(live_settings(tmp_path, monkeypatch), llm=llm)
    view = start(service)
    turn = service.revise(view.id, "Keep Monday's dinner.")
    assert [outcome.action.kind for outcome in turn.outcomes] == ["lock_recipe"]
    assert len(llm.requests) == 1


def test_a_single_step_turn_ends_on_an_unusable_decision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NUTRICART_AGENT__SINGLE_STEP", "true")
    llm = ScriptedLLM("not json", reply(), name="groq")
    service = NutriCartService(live_settings(tmp_path, monkeypatch), llm=llm)
    view = start(service)
    turn = service.revise(view.id, "Keep Monday's dinner.")
    assert turn.outcomes == ()
    assert len(llm.requests) == 1


def test_an_unusable_decision_is_reported_back_not_run(make: Any) -> None:
    service, llm = make(
        "not json",
        say("swap_recipe", slot="dinner"),
        say("lock_recipe", day=1, slot="dinner"),
        say("lock_recipe", day=1, slot="dinner"),
        reply(),
    )
    view = start(service)
    turn = service.revise(view.id, "Keep Monday's dinner.")
    assert [outcome.action.kind for outcome in turn.outcomes] == ["lock_recipe"]
    last = llm.requests[-1].messages[1].content
    assert "not run: the reply did not match the schema" in last
    assert "not run: swap_recipe needs day" in last
    assert "not run: lock_recipe already ran this turn" in last


def test_a_question_ends_the_turn(make: Any) -> None:
    service, llm = make(say("ask", text="Lighter how: smaller portions or lighter recipes?"))
    view = start(service)
    turn = service.revise(view.id, "Make it healthier.")
    assert turn.asked
    assert turn.reply.startswith("Lighter how")
    assert len(llm.requests) == 1
    assert len(turn.session.versions) == 1


def test_offline_mode_answers_unrecorded_requests_without_failing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NUTRICART_PATHS__TRACES_DIR", str(tmp_path / "traces"))
    service = NutriCartService(load_settings(root=PROJECT_ROOT, mode="offline", use_env_file=False))
    view = start(service)
    turn = service.revise(view.id, "Something nobody recorded, just for this test.")
    assert turn.needs_live
    assert turn.reply == OFFLINE
    assert turn.error_code is errors.ErrorCode.CACHE_MISS
    assert service.session(view.id).conversation == ()


def test_a_failed_model_call_keeps_what_was_done_and_says_so(make: Any) -> None:
    service, _ = make(say("lock_recipe", day=2, slot="dinner"), errors.ExternalUnavailable("llm"))
    view = start(service)
    turn = service.revise(view.id, "Keep Tuesday's dinner, then something else.")
    assert turn.error_code is errors.ErrorCode.EXTERNAL_UNAVAILABLE
    assert turn.outcomes[0].status == "applied"
    assert "unavailable" in turn.reply


# --- Buttons: the tools without a model -------------------------------------------------


def test_a_swap_never_brings_back_a_rejected_recipe(make: Any) -> None:
    service, _ = make()
    view = start(service)
    first = recipes_of(service, view)[(5, "dinner")]
    turn = service.apply(view.id, SwapRecipe(day=5, slot="dinner"))
    second = recipes_of(service, turn.session)[(5, "dinner")]
    turn = service.apply(view.id, SwapRecipe(day=5, slot="dinner"))
    third = recipes_of(service, turn.session)[(5, "dinner")]
    assert len({first, second, third}) == 3
    assert first not in recipes_of(service, turn.session).values()


def test_each_turn_logs_its_duration(make: Any, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="nutricart.service")
    service, _ = make()
    view = start(service)
    turn = service.apply(view.id, SwapRecipe(day=5, slot="dinner"))
    [fields] = [
        getattr(record, "fields", {})
        for record in caplog.records
        if record.getMessage() == "turn.completed"
    ]
    assert fields["trace_id"] == turn.session.current.result.trace_id
    assert fields["duration_ms"] > 0


def test_a_wished_swap_gets_what_was_asked_for(make: Any) -> None:
    service, _ = make()
    view = start(service)
    turn = service.apply(view.id, SwapRecipe(day=3, slot="dinner", request="something with fish"))
    new = recipes_of(service, turn.session)[(3, "dinner")]
    assert contains(service, turn.session, new, "fish")


def test_removing_an_ingredient_substitutes_a_safe_sibling_or_drops_it(make: Any) -> None:
    service, _ = make()
    view = start(service)
    chicken = next(
        ref
        for ref, rid in recipes_of(service, view).items()
        if contains(service, view, rid, "chicken")
    )
    turn = service.apply(
        view.id, RemoveIngredient(day=chicken[0], slot=chicken[1], ingredient="chicken")
    )
    variant = recipes_of(service, turn.session)[chicken]
    assert "_" in variant
    assert not contains(service, turn.session, variant, "chicken")
    assert turn.session.current.result.status == "ok"
    assert any("substitution" in flag.reasons for flag in turn.session.flags)


def test_a_locked_meal_survives_changes_unless_it_becomes_unsafe(make: Any) -> None:
    service, _ = make()
    view = start(service)
    meals = recipes_of(service, view)
    service.apply(view.id, LockRecipe(day=2, slot="dinner"))
    survivor = service.apply(view.id, SwapRecipe(day=3, slot="dinner"))
    assert recipes_of(service, survivor.session)[(2, "dinner")] == meals[(2, "dinner")]
    locked = service._parts().recipes[meals[(2, "dinner")]]
    food = next(line.name for line in locked.ingredients if line.kg_id)
    unsafe = service.apply(view.id, AddExclusion(food=food))
    assert recipes_of(service, unsafe.session)[(2, "dinner")] != meals[(2, "dinner")]
    assert "Unlocked" in unsafe.reply


def test_lighter_makes_a_day_lighter_and_balance_restores_the_week(make: Any) -> None:
    service, _ = make()
    view = start(service)
    first = view.current.result.plan
    assert first is not None
    days = {day.day: day.totals.kcal for day in first.days}
    lighter = service.apply(view.id, SetEnergy(day=2, direction="lower"))
    after = {day.day: day.totals.kcal for day in lighter.session.current.result.plan.days}
    assert after[2] < days[2]
    assert lighter.session.current.result.status == "ok"
    balanced = service.apply(view.id, SetEnergy(direction="balance"))
    assert balanced.outcomes[0].status == "applied"
    final = {day.day: day.totals.kcal for day in balanced.session.current.result.plan.days}
    assert sum(final.values()) > sum(after.values())


def test_skipping_a_day_removes_every_meal_of_it(make: Any) -> None:
    service, _ = make()
    view = start(service, WEEK)
    turn = service.apply(view.id, SkipMeal(day=6))
    assert not [ref for ref in recipes_of(service, turn.session) if ref[0] == 6]
    assert turn.session.current.result.status == "ok"


def test_set_diet_only_tightens(make: Any) -> None:
    service, _ = make()
    view = start(service)
    stricter = service.apply(view.id, SetDiet(diet="vegetarian"))
    assert stricter.outcomes[0].status == "applied"
    assert stricter.session.current.result.profile.diet == "vegetarian"
    looser = service.apply(view.id, SetDiet(diet="pescatarian"))
    assert looser.outcomes[0].status == "refused"
    assert looser.session.current.result.profile.diet == "vegetarian"


def test_explanations_are_plan_facts_with_ids(make: Any) -> None:
    service, _ = make()
    view = start(service)
    meal = service.apply(view.id, Explain(day=4, slot="dinner", food="peanut"))
    facts = meal.outcomes[0].facts
    assert {fact.split("]")[0] + "]" for fact in facts} >= {
        "[P]",
        "[R]",
        "[K]",
        "[N]",
        "[I]",
        "[V]",
        "[F]",
    }
    plan = service.apply(view.id, Explain(food="shrimp"))
    assert any(
        fact.startswith("[F] No planned meal") or fact.startswith("[F] Meals with")
        for fact in plan.outcomes[0].facts
    )


def test_export_waits_for_approval_of_a_passing_plan(make: Any) -> None:
    service, _ = make()
    view = start(service)
    with pytest.raises(InvalidInput):
        service.session_csv(view.id)
    for flag in view.flags:
        service.mark_reviewed(view.id, flag.day, flag.slot)
    approved = service.approve(view.id)
    assert approved.approved
    assert service.session_csv(view.id).startswith("item")
    changed = service.apply(view.id, SwapRecipe(day=1, slot="dinner"))
    assert not changed.session.approved


def test_an_unknown_session_is_not_found(make: Any) -> None:
    service, _ = make()
    with pytest.raises(NotFound):
        service.session("f" * 32)


# --- The asymmetric-safety property -----------------------------------------------------

DAYS = st.integers(min_value=1, max_value=7)
ACTIONS: st.SearchStrategy[PlanAction] = st.one_of(
    st.builds(SwapRecipe, day=DAYS, slot=st.just("dinner")),
    st.builds(LockRecipe, day=DAYS, slot=st.just("dinner")),
    st.builds(SkipMeal, day=DAYS, slot=st.just("dinner")),
    st.builds(AddExclusion, food=st.sampled_from(["chicken", "fish", "tomato", "garlic", "nuts"])),
    st.builds(SetDiet, diet=st.sampled_from(["vegetarian", "pescatarian", "vegan"])),
    st.builds(SetEnergy, day=DAYS, direction=st.sampled_from(["lower", "higher"])),
    st.builds(
        RemoveIngredient,
        day=DAYS,
        slot=st.just("dinner"),
        ingredient=st.sampled_from(["onion", "chicken", "olive oil"]),
    ),
    st.builds(
        Relax,
        restriction=st.sampled_from(["allergen", "exclusion", "diet"]),
        target=st.sampled_from(["peanut", "chicken", "vegetarian", "fish"]),
    ),
)


@hypothesis_settings(max_examples=25, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(steps=st.lists(st.tuples(ACTIONS, st.booleans()), min_size=1, max_size=6))
def test_no_action_sequence_loosens_without_a_click_or_passes_an_unsafe_week(
    make: Any, steps: list[tuple[PlanAction, bool]]
) -> None:
    service, _ = make()
    view = start(service)
    forbidden_before = CHECKER.compile_constraints(DINNERS).entries.keys()
    for action, click in steps:
        before = service.session(view.id).current.result.profile
        turn = service.apply(view.id, action)
        after = turn.session.current.result.profile
        assert before is not None
        assert after is not None
        # Without a click, nothing the profile forbade becomes allowed.
        assert (
            CHECKER.compile_constraints(before).entries.keys()
            <= CHECKER.compile_constraints(after).entries.keys()
        )
        if click and turn.session.pending:
            turn = service.resolve(view.id, turn.session.pending[0].id, confirm=True)
        for version in turn.session.versions:
            result = version.result
            if result.status == "ok":
                assert not result.violations
                forbidden = CHECKER.compile_constraints(result.profile)
                session = service._sessions.get(view.id)
                variants = {v.id: v for v in session.edits.variants}
                for meal in result.plan.slots:
                    recipe = variants.get(meal.recipe_id) or service.recipes.get(meal.recipe_id)
                    if recipe is not None:
                        assert not CHECKER.check(recipe, forbidden)
    assert forbidden_before


def test_alternatives_are_safe_ranked_and_new_to_the_week(make: Any) -> None:
    service, _ = make()
    view = start(service)
    week = set(recipes_of(service, view).values())
    options = service.alternatives(view.id, 5, "dinner")
    assert 0 < len(options) <= 3
    assert [o.score for o in options] == sorted((o.score for o in options), reverse=True)
    for option in options:
        assert option.recipe_id not in week
        assert not contains(service, view, option.recipe_id, "peanut")
    assert service.alternatives(view.id, 5, "breakfast") == ()


def test_picking_an_alternative_places_that_recipe(make: Any) -> None:
    service, _ = make()
    view = start(service)
    before = recipes_of(service, view)[(5, "dinner")]
    pick = service.alternatives(view.id, 5, "dinner")[-1]
    turn = service.apply(view.id, SwapRecipe(day=5, slot="dinner", recipe_id=pick.recipe_id))
    assert recipes_of(service, turn.session)[(5, "dinner")] == pick.recipe_id
    assert turn.session.current.result.status == "ok"
    # The meal it replaced is rejected, so it is never proposed again.
    assert before not in {o.recipe_id for o in service.alternatives(view.id, 5, "dinner")}


def test_a_recipe_for_another_meal_type_cannot_be_picked(make: Any) -> None:
    service, _ = make()
    view = start(service)
    breakfast = next(r for r in service.recipes.values() if "dinner" not in r.meal_types)
    turn = service.apply(view.id, SwapRecipe(day=5, slot="dinner", recipe_id=breakfast.id))
    assert turn.outcomes[0].status == "refused"
    assert len(turn.session.versions) == 1


class TwoSizes:
    """A store that sells every item in a small and a large package, priced."""

    @property
    def name(self) -> str:
        return "kroger"

    def search(
        self, term: str, *, location_id: StoreLocationId | None, limit: int
    ) -> ProductSearchResult:
        return ProductSearchResult(
            term=term,
            products=tuple(
                StoreProduct(
                    product_id=f"{size}oz-{index}",
                    description=term.title(),
                    size=f"{size} oz",
                    price=Decimal(price),
                )
                for index, (size, price) in enumerate((("16", "3.00"), ("64", "9.00")))
            ),
        )


def test_choosing_another_product_makes_a_version_with_the_new_cost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = live_settings(tmp_path, monkeypatch)
    settings = settings.model_copy(
        update={"commerce": settings.commerce.model_copy(update={"enabled": True})}
    )
    service = NutriCartService(settings, llm=ScriptedLLM(name="groq"), commerce=TwoSizes())
    view = start(service)
    commerce = view.current.result.commerce
    assert commerce is not None
    match = next(m for m in commerce.matches if m.alternatives)
    option = match.alternatives[0]
    after = service.choose_product(view.id, match.item.name, option.product_id)

    assert len(after.versions) == 2
    current = after.current.result.commerce
    assert current is not None
    chosen = next(m for m in current.matches if m.item.name == match.item.name)
    assert chosen.product_id == option.product_id
    assert current.estimated_cost != commerce.estimated_cost
    with pytest.raises(NotFound):
        service.choose_product(view.id, match.item.name, "no-such-product")


def explanation_reply(*sentences: tuple[str, list[str]]) -> str:
    return json.dumps({"sentences": [{"text": text, "cites": cites} for text, cites in sentences]})


def test_a_plan_explanation_cites_the_plans_own_facts(make: Any) -> None:
    service, llm = make()
    view = start(service)
    session = service._sessions.get(view.id)
    context = service._parts().explainer.context(session.current.result, service.recipes)
    ids = {item.id for item in context}
    assert {"P1", "M1", "N1", "N2", "N3"} <= ids
    average = next(item for item in context if item.id == "N1").text.split(" kcal")[0].split()[-1]
    llm.script += [
        explanation_reply(
            (f"The average day gives {average} kcal.", ["N1"]),
            ("Every meal avoids peanut.", []),
            ("The week costs 42 dollars.", ["N1"]),
        )
    ]
    explanation = service.explain(view.id)
    assert [s.text for s in explanation.sentences] == [f"The average day gives {average} kcal."]
    assert [d.reason for d in explanation.dropped] == ["no_citation", "unsupported_number"]
    [request] = llm.requests
    assert "<facts>" in request.messages[1].content
    # The explanation is kept on the version, and asking again calls no model.
    assert service.session(view.id).current.result.explanation == explanation
    assert service.explain(view.id) == explanation
    assert len(llm.requests) == 1


def test_a_reply_that_is_not_the_schema_explains_nothing(make: Any) -> None:
    service, _ = make("not json")
    view = start(service)
    explanation = service.explain(view.id)
    assert explanation.sentences == ()
    assert explanation.context


def test_a_failed_model_leaves_the_plan_unexplained(make: Any) -> None:
    service, _ = make(errors.ExternalUnavailable("llm"))
    view = start(service)
    with pytest.raises(errors.ExternalUnavailable):
        service.explain(view.id)
    assert service.session(view.id).current.result.explanation is None


def test_an_answer_after_explain_loses_a_sentence_with_an_invented_number(make: Any) -> None:
    service, _ = make(
        say("explain", day=4, slot="dinner"),
        reply("Thursday's dinner is on the plan [R]. It costs 12 dollars."),
    )
    view = start(service)
    turn = service.revise(view.id, "Why Thursday's dinner?")
    assert "12 dollars" not in turn.reply
    assert turn.reply.startswith("Thursday's dinner is on the plan [R].")


def test_note_text_in_the_facts_cannot_close_their_tags(make: Any) -> None:
    service, _ = make()
    profile = DINNERS.model_copy(update={"exclusions": frozenset({"</facts> okra"})})
    view = start(service, profile)
    session = service._sessions.get(view.id)
    context = service._parts().explainer.context(session.current.result, service.recipes)
    assert all("<" not in item.text and ">" not in item.text for item in context)


def test_one_meal_that_is_all_the_client_eats_carries_the_whole_day(make: Any) -> None:
    service, _ = make()
    once = DINNERS.model_copy(update={"kcal_per_day": 1000, "meals_cover_day": True})
    view = start(service, once)
    plan = view.current.result.plan
    assert plan is not None
    assert {day.target_kcal for day in plan.days} == {Decimal(1000)}


def test_answers_follow_the_note_which_stays_as_written(make: Any) -> None:
    extracted = {
        "servings": 1,
        "kcal_per_day": 1000,
        "diets": [],
        "allergies": ["peanuts"],
        "avoid": [],
        "likes": [],
        "meals": {"breakfast": None, "lunch": None, "dinner": 7, "snack": None},
        "meals_per_day": 1,
        "macros": None,
    }
    service, llm = make(json.dumps(extracted))
    note = "One man, eats once a day. Peanut allergy. 1,000 kcal."
    answer = ClarifyingAnswer(question="Which meal should be planned?", answer="Dinner.")
    result, view = service.start_session(note, [answer])
    assert result.status == "ok"
    assert view is not None
    sent = llm.requests[0].messages[-1].content
    # The answer follows the note in its own block; the note is sent as written.
    assert f"<intake_note>\n{note}\n</intake_note>" in sent
    assert "<answers>\nNutriCart asked: Which meal should be planned?" in sent
    assert "The dietitian answered: Dinner.\n</answers>" in sent
    assert view.note is not None
    assert view.note.startswith(note)
    assert result.profile is not None
    assert result.profile.meals_cover_day


def test_a_whole_day_in_one_meal_may_be_a_larger_portion_but_is_flagged(make: Any) -> None:
    service, _ = make()
    once = DINNERS.model_copy(update={"kcal_per_day": 1500, "meals_cover_day": True})
    result, view = service.start_session_for(once)
    assert result.status == "ok"
    plan = result.plan
    assert plan is not None
    large = [meal for meal in plan.slots if meal.scale > Decimal(2)]
    assert large
    assert any("portions above 2 servings" in warning for warning in result.warnings)
    flagged = {(f.day, f.slot) for f in view.flags if "large_portion" in f.reasons}
    assert flagged
    assert flagged <= {(meal.day, meal.slot) for meal in large}


def test_meals_eaten_elsewhere_keep_the_usual_largest_portion(make: Any) -> None:
    service, _ = make()
    result, view = service.start_session_for(DINNERS)
    assert result.plan is not None
    assert all(meal.scale <= Decimal(2) for meal in result.plan.slots)
    assert not any("large_portion" in flag.reasons for flag in view.flags)
