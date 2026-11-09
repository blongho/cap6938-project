# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The demo: an intake note in, a checked week out, then revised and approved.

Run it with ``uv run nox -s demo`` or ``nutricart-demo``. It calls the application service
and only presents what comes back: every number, match, status and action is the
service's. Text that came from a note or a model is shown escaped, never as markdown, so a
note or a reply cannot inject links or formatting into the page.

A generated plan opens a revision session. The dietitian revises it with recipe buttons,
which need no model, or in the chat; confirms or declines any loosening on its card; and
approves the plan, which unlocks the export.
"""

import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, wait
from decimal import Decimal
from functools import partial
from typing import Final, get_args

import streamlit as st
from pydantic import JsonValue

from nutricart.agent.session import meal_name
from nutricart.config import load_settings
from nutricart.domain.errors import ErrorCode, NutriCartError
from nutricart.domain.models import (
    AddExclusion,
    BaselineComparison,
    ClarifyingAnswer,
    ClientProfile,
    LockRecipe,
    MealType,
    Mode,
    PlanAction,
    PlannedMeal,
    PlanResult,
    RankedRecipe,
    Recipe,
    RemoveIngredient,
    SessionView,
    SwapRecipe,
    ToolOutcome,
    TurnResult,
)
from nutricart.domain.vocabulary import ALLERGEN_LABELS, DIET_LABELS, RECIPE_TAG_LABELS
from nutricart.interfaces.ui.appearance import apply_appearance
from nutricart.interfaces.ui.cart import finish_sign_in
from nutricart.interfaces.ui.intake import confirm_profile, parse_for_review
from nutricart.interfaces.ui.shopping import shopping
from nutricart.interfaces.ui.text import plain
from nutricart.observability import semconv
from nutricart.observability.context import step_listener
from nutricart.parser.intake import note_with_answers
from nutricart.service import NutriCartService
from nutricart.shopping.builder import meal_amounts
from nutricart.shopping.units import format_quantity

_TITLE: Final = "NutriCart"
_DISCLAIMER: Final = (
    "Research prototype. NutriCart drafts plans for a registered dietitian to review. "
    "It is not a medical device, and it works on synthetic data only."
)
_STATUS: Final[Mapping[str, tuple[str, str]]] = {
    "ok": ("✅", "Draft generated — automated checks passed"),
    "needs_clarification": ("❓", "Needs clarification"),
    "infeasible": ("⛔", "Available recipes cannot meet these targets"),
    "error": ("⚠️", "Planning failed"),
}
_SLOTS: Final[tuple[MealType, ...]] = get_args(MealType)
_HUNDREDTH: Final = Decimal("0.01")
_SCENARIO: Final = "scenario:"
_RECOVERY_EVENTS: Final = {semconv.EVENT_FAULT: "injected fault", semconv.EVENT_RETRY: "retry"}
_FLAG_TEXT: Final[Mapping[str, str]] = {
    "substitution": "changed by a substitution",
    "large_portion": "above the configured usual portion; check the servings shown",
    "near_tolerance": "its day is near the energy tolerance",
    "low_preference": "matches none of the client's preferences",
}
_TICK_S: Final = 0.1
_STAGE_NAMES: Final[Mapping[str, str]] = {
    "parse": "Reading the note",
    "constraints": "Applying the knowledge graph's constraints",
    "feasibility": "Checking that enough safe recipes exist",
    "retrieve": "Finding candidate recipes",
    "filter": "Removing unsafe recipes",
    "rerank": "Ranking the safe recipes",
    "select": "Choosing the week's meals",
    "portions": "Setting portions to the energy targets",
    "repair": "Repairing days off target",
    "verify": "Verifying nutrition and safety",
    "list": "Building the shopping list",
    "commerce": "Matching store products and prices",
    "explain": "Writing the explanation from the plan's facts",
}
_AGENT_STAGE: Final = "Running: {}"
_EXPLAIN_HELP: Final = (
    "The language model explains why this week fits the client, using only facts NutriCart "
    "takes from the checked plan. Each sentence cites its facts, and any sentence that cites "
    "none, or states a number they do not contain, is left out. The plan itself never changes."
)
_EXPLAIN_OFFLINE: Final = (
    "Offline mode has recorded explanations only for the demo scenarios' first plans. "
    "Switch to live mode to explain this version."
)
_BASELINE_HELP: Final = (
    "What one prompt to the same language model gives for this note, with no knowledge "
    "graph, retrieval or verifier. NutriCart's safety check then judges each of its meals "
    "against the profile NutriCart parsed. Nothing here changes NutriCart's plan."
)
_BASELINE_OFFLINE: Final = (
    "Offline mode has no recorded LLM-only answer for this note. Switch to live mode, or "
    "choose a recorded research example."
)
_FACT_KINDS: Final[Mapping[str, str]] = {
    "profile": "profile",
    "meal": "meal",
    "nutrition": "nutrition",
    "safety": "safety check",
    "rejection": "rejected recipes",
}
_DROP_TEXT: Final[Mapping[str, str]] = {
    "no_citation": "cited no fact",
    "unknown_citation": "cited a fact it was not given",
    "too_many_citations": "needed more facts than a sentence may cite",
    "unsupported_number": "stated a number its facts do not contain",
    "over_limit": "went past the sentence limit",
}


@st.cache_resource(show_spinner=False)
def service(mode: Mode | None, faults: bool = False) -> NutriCartService:
    """One service per mode and fault setting for the life of the server.

    ``None`` is the configured mode. With ``faults``, the fault toggle's file is loaded over
    the environment, as an explicit choice; its scripted faults restart with every run, so
    one service serves them all.
    """
    if not faults:
        return NutriCartService(load_settings(mode=mode))
    base = load_settings(mode=mode)
    return NutriCartService(load_settings(mode=mode, forced=(base.resolve(base.ui.fault_config),)))


def main() -> None:
    """Separate the editable intake from the active checked plan and any failed candidate."""
    st.set_page_config(page_title=_TITLE, page_icon="🥗", layout="wide")
    apply_appearance()
    st.title(_TITLE)
    st.caption(_DISCLAIMER)
    try:
        default = service(None)
        if finish_sign_in(default):
            return
        _workspace(default)
    except NutriCartError as exc:
        st.error(plain(exc.message))
        for messages in exc.errors.values():
            for message in messages:
                st.write(plain(message))
        st.info("Review the current plan before retrying. Your intake is still available.")
        if st.button("Return to current workspace", key="recover"):
            st.rerun()


def _workspace(default: NutriCartService) -> None:
    notes = {f"{_SCENARIO}{item.id}": (item.title, item.note or "") for item in default.scenarios()}
    notes |= {item.id: (item.id, item.note) for item in default.example_notes()}
    with st.sidebar:
        st.header("Examples & settings")
        scenario = st.selectbox(
            "Scenario or example note", options=list(notes), format_func=lambda key: notes[key][0]
        )
        modes: tuple[Mode, ...] = get_args(Mode)
        mode = st.radio(
            "Mode",
            options=modes,
            index=modes.index(default.settings.mode),
            horizontal=True,
            key="mode",
        )
        if st.session_state.get("loaded_scenario") != scenario:
            st.session_state["note"] = notes[scenario][1]
            st.session_state["faults"] = any(
                f"{_SCENARIO}{item.id}" == scenario and item.faults for item in default.scenarios()
            )
            st.session_state["loaded_scenario"] = scenario
            st.session_state.pop("prepared_profile", None)
        with st.expander("Research settings"):
            faults = st.toggle(
                "Inject faults",
                key="faults",
                help="Replay failures; inspect recovery in Research tools.",
            )
    active = st.session_state.get("result")
    with st.expander("1 · Intake and profile", expanded=active is None):
        note = st.text_area("Synthetic intake note", key="note", height=260)
        supported = mode != "offline" or note in {value[1] for value in notes.values()}
        if mode == "offline":
            st.info(
                "Offline demo: recorded notes and suggested conversations "
                "work without a network. Free-text clarification "
                "needs configured live mode."
            )
        if not supported:
            st.warning(
                "Choose a recorded example or switch to configured live mode to read this note."
            )
        prepared = st.session_state.get("prepared_profile")
        if st.button(
            "Review intake",
            type="secondary" if prepared and prepared[0] == note else "primary",
            disabled=not note.strip() or not supported,
        ):
            chosen = service(mode if mode != default.settings.mode else None, faults)
            st.session_state["profile_answers"] = []
            st.session_state.pop("prepared_profile", None)
            with st.spinner("Reading intake…"):
                parse_for_review(chosen, note)
        chosen = service(mode if mode != default.settings.mode else None, faults)
        if (confirmed := confirm_profile(chosen, note)) is not None:
            _plan(
                chosen,
                note,
                st.session_state.get("profile_answers", ()),
                mode,
                confirmed=confirmed,
                faults=faults,
            )
            st.rerun()
    candidate = st.session_state.get("candidate")
    if st.session_state.get("generation_error"):
        st.error(plain(st.session_state["generation_error"]))
    if candidate is not None:
        st.warning("The replacement needs attention. Your previous plan has been retained.")
        with st.expander("Replacement result", expanded=True):
            st.write(
                plain(
                    candidate.clarification
                    or "\n".join(candidate.details)
                    or "Planning did not complete."
                )
            )
    stored = st.session_state.get("result")
    if stored is None:
        return
    _result, used_mode = stored
    stale = (
        note != st.session_state.get("asked_note")
        or mode != used_mode
        or faults != st.session_state.get("planned_faults", False)
    )
    st.session_state["stale_intake"] = stale
    if stale:
        st.warning(
            "This plan uses an earlier intake or mode. Return "
            "to that intake or generate a replacement before "
            "approving or exporting."
        )
        st.button("Return to active intake", on_click=_return_to_active)
    st.caption(f"Active plan mode: {used_mode}. The profile below belongs to the displayed plan.")
    svc = service(
        used_mode if used_mode != default.settings.mode else None,
        st.session_state.get("planned_faults", False),
    )
    view = _session(svc)
    if view is None:
        st.warning("This revision session has ended. Generate a new plan; exports remain locked.")
        return
    _show(svc, view.current.result, used_mode, view)


def _return_to_active() -> None:
    st.session_state["note"] = st.session_state.get("asked_note", "")
    st.session_state["mode"] = st.session_state["result"][1]
    st.session_state["faults"] = st.session_state.get("planned_faults", False)
    st.session_state.pop("candidate", None)
    st.session_state.pop("prepared_profile", None)


def _plan(
    svc: NutriCartService,
    note: str,
    answers: Sequence[ClarifyingAnswer],
    mode: Mode,
    *,
    confirmed: ClientProfile | None = None,
    faults: bool = False,
) -> None:
    """Activate only a successful candidate; failed replacement attempts preserve active work."""
    work = (
        partial(svc.plan_confirmed, confirmed)
        if confirmed is not None
        else partial(svc.plan, note, answers)
    )
    try:
        result = _timed("Planning", "planned", work)
    except NutriCartError as exc:
        st.session_state["generation_error"] = exc.message
        return
    st.session_state.pop("generation_error", None)
    if st.session_state.get("note", note) != note or st.session_state.get("mode", mode) != mode:
        st.session_state["generation_error"] = (
            "The intake changed during generation. Review it and generate again."
        )
        return
    if result.status != "ok":
        st.session_state["candidate"] = result
        return
    view = svc.activate_plan(result, note=note_with_answers(note, answers) if answers else note)
    st.session_state["result"] = (result, mode)
    st.session_state["answers"] = list(answers)
    st.session_state["asked_note"] = note
    st.session_state["planned_faults"] = faults
    st.session_state["session"] = view.id
    st.session_state["next_tab"] = "2 · Review week"
    _show_all_meals()
    st.session_state.pop("candidate", None)
    st.session_state.pop("turn", None)


def _session(svc: NutriCartService) -> SessionView | None:
    session_id = st.session_state.get("session")
    if session_id is None:
        return None
    try:
        return svc.session(session_id)
    except NutriCartError as exc:
        st.warning(plain(exc.message))
        st.session_state.pop("session", None)
        return None


def _show(svc: NutriCartService, result: PlanResult, mode: Mode, view: SessionView | None) -> None:
    icon, label = _STATUS[result.status]
    if view is not None and view.approved:
        label = "Approved plan"
    version = f" · version {view.current.number}" if view is not None else ""
    took = st.session_state.get("elapsed")
    timing = f" · {took[0]} in {took[1]:.1f} s" if took is not None else ""
    headline = f"{icon} **{label}**{version}{timing}"
    if result.status == "ok":
        st.success(headline)
    elif result.status == "needs_clarification":
        st.warning(headline)
    else:
        st.error(headline)
    if result.clarification:
        st.warning(plain(result.clarification))
    for detail in result.details:
        st.write(f"- {plain(detail)}")
    for warning in result.warnings:
        st.warning(plain(warning))
    if result.error_code is not None and result.status == "error":
        st.caption(f"Error code `{result.error_code.value}`. Quote the trace id if you report it.")

    if destination := st.session_state.pop("next_tab", None):
        st.session_state["workspace-tab"] = destination
    review, nutrition, shopping_tab = st.tabs(
        ["2 · Review week", "Nutrition & profile", "3 · Shopping & export"],
        key="workspace-tab",
        on_change="rerun",
    )
    if view is not None:
        with review:
            _review(svc, view, mode)
            with st.expander("Version history and restore"):
                _versions(svc, view)
        with nutrition:
            _profile(result)
            _nutrition(svc, result)
            with st.expander("Why this plan fits"):
                _explanation(svc, result, view)
        with shopping_tab:
            shopping(svc, view, mode)
    with st.sidebar.expander("Research tools"):
        st.caption("Research diagnostics do not change the reviewed plan.")
        with st.expander("Recipes, quantities and safety rejections"):
            _recipes(svc, result, view)
        with st.expander("LLM-only comparison"):
            _baseline(svc, result)
        with st.expander("Trace and recovery"):
            _trace(svc.trace(result.trace_id))


# --- Explanation ----------------------------------------------------------------------


def _explanation(svc: NutriCartService, result: PlanResult, view: SessionView) -> None:
    if result.status != "ok":
        st.info("Only a plan that passed every check is explained.")
        return
    explanation = result.explanation
    if explanation is None:
        st.caption(_EXPLAIN_HELP)
        if not svc.explanation_available(view.id):
            st.info(_EXPLAIN_OFFLINE)
            return
        if st.button("Explain this plan", key=f"explain-{view.current.number}"):
            try:
                _timed("Explaining", "explained", partial(svc.explain, view.id))
            except NutriCartError as exc:
                if exc.code is ErrorCode.CACHE_MISS:
                    st.info(_EXPLAIN_OFFLINE)
                else:
                    st.error(plain(exc.message))
                return
            st.rerun()
        return
    if not explanation.sentences:
        st.warning(
            "No sentence the model wrote could be checked against the plan's facts, so none "
            "is shown."
        )
    facts = {item.id: item for item in explanation.context}
    for sentence in explanation.sentences:
        # Each citation reads as what it is, and hovering shows the facts it stands for.
        badges = " ".join(
            f":gray-badge[{_FACT_KINDS[facts[cite].kind]} {cite}]" for cite in sentence.cites
        )
        cited = "\n\n".join(f"**{cite}** {plain(facts[cite].text)}" for cite in sentence.cites)
        st.markdown(f"{plain(sentence.text)} {badges}", help=cited)
        with st.expander("Evidence: " + ", ".join(sentence.cites)):
            st.markdown(cited)
    if explanation.dropped:
        reasons = Counter(dropped.reason for dropped in explanation.dropped)
        st.caption(
            "Left out: "
            + "; ".join(f"{count} that {_DROP_TEXT[reason]}" for reason, count in reasons.items())
            + "."
        )
    with st.expander(f"The {len(explanation.context)} facts the model was given"):
        for item in explanation.context:
            st.markdown(f":gray-badge[{_FACT_KINDS[item.kind]} {item.id}] {plain(item.text)}")


# --- The LLM-only baseline ---------------------------------------------------------------


def _baseline(svc: NutriCartService, result: PlanResult) -> None:
    """The A0 baseline's week for the same note, each meal judged by the safety check."""
    st.caption(_BASELINE_HELP)
    if result.profile is None:
        st.info("The note has no profile yet to check an LLM-only week against.")
        return
    key = f"baseline-{result.trace_id}"
    comparison: BaselineComparison | None = st.session_state.get(key)
    if comparison is None:
        if not svc.baseline_available(st.session_state.get("asked_note", "")):
            st.info(_BASELINE_OFFLINE)
            return
        if not st.button("Ask the LLM alone", key=f"ask-{key}"):
            return
        note = st.session_state.get("asked_note", "")
        try:
            comparison = _timed(
                "Asking the LLM alone",
                "answered",
                partial(svc.compare_baseline, note, result.profile),
            )
        except NutriCartError as exc:
            st.error(plain(exc.message))
            return
        st.session_state[key] = comparison
    if comparison.error_code is ErrorCode.CACHE_MISS:
        st.info(_BASELINE_OFFLINE)
        return
    if comparison.error_code is not None:
        st.error(
            f"The LLM alone gave no usable week (error `{comparison.error_code.value}`). "
            "Its reply did not match the plan's shape, which is itself one of its failure modes."
        )
        return
    if comparison.question is not None:
        st.info(f"The LLM alone asked instead of planning: {plain(comparison.question)}")
        return
    total = len(comparison.meals)
    if comparison.unsafe:
        st.error(
            f"The safety check rejects {comparison.unsafe} of the {total} meals the LLM alone "
            "planned. NutriCart never shows a week that fails this check."
        )
    else:
        st.success(f"The safety check finds nothing unsafe in the {total} meals the LLM planned.")
    st.dataframe(
        [
            {
                "Day": meal.day,
                "Meal": meal.slot,
                "LLM-only meal": meal.title,
                "Safety check": (
                    "; ".join(
                        f"{violation.ingredient}: {' → '.join(violation.kg_path)}"
                        for violation in meal.violations
                    )
                    or "passes"
                ),
            }
            for meal in sorted(comparison.meals, key=lambda m: (m.day, _SLOTS.index(m.slot)))
        ],
        hide_index=True,
        width="stretch",
    )
    st.caption(f"Trace `{comparison.trace_id}`")


# --- Review and revise ------------------------------------------------------------------


def _review(svc: NutriCartService, view: SessionView, mode: Mode) -> None:
    if st.session_state.get("stale_intake", False):
        st.info("Return to the active intake before reviewing or changing this version.")
        _profile(view.current.result)
        return
    _approval(svc, view)
    for pending in view.pending:
        with st.container(border=True):
            st.warning(f"Waiting for your confirmation: {plain(pending.summary)}.", icon="🔓")
            st.caption(
                "The agent cannot loosen the profile itself. Nothing changes until you click."
            )
            confirm, decline = st.columns(2)
            if confirm.button(
                f"Apply: {pending.summary}", key=f"confirm-{pending.id}", type="primary"
            ):
                _remember(
                    _timed(
                        "Re-planning",
                        "updated",
                        partial(
                            svc.resolve,
                            view.id,
                            pending.id,
                            confirm=True,
                            expected_version=view.current.number,
                        ),
                    )
                )
            if decline.button(
                f"Keep current {pending.restriction} restriction", key=f"decline-{pending.id}"
            ):
                _remember(
                    _timed(
                        "Re-planning",
                        "updated",
                        partial(
                            svc.resolve,
                            view.id,
                            pending.id,
                            confirm=False,
                            expected_version=view.current.number,
                        ),
                    )
                )
    if (pattern := view.pattern) is not None:
        with st.container(border=True):
            st.info(plain(pattern.question), icon="🔁")
            if st.button(f"Exclude {pattern.food}", key=f"pattern-{pattern.food}"):
                _act(svc, view, AddExclusion(food=pattern.food))
    if st.button(
        "Undo last change",
        disabled=len(view.versions) < 2 or st.session_state.get("stale_intake", False),
    ):
        svc.restore(view.id, view.current.number - 1, expected_version=view.current.number)
        st.rerun()
    if view.current.diff is not None:
        st.info(
            f"Version {view.current.number}: {plain(view.current.cause)} "
            f"Approval is required again after a change."
        )
        for detail in view.current.diff.details:
            st.write(plain(detail))
    _cards(svc, view)
    with st.expander("Revise in conversation"):
        _chat(svc, view, mode)


def _show_all_meals() -> None:
    """Return from a filtered review to the complete week."""
    st.session_state["meal-view"] = "By day"
    st.session_state["review-day"] = 0


def _review_flagged() -> None:
    """Clear day filters so the next required review cannot be hidden."""
    st.session_state["meal-view"] = "Needs review"
    st.session_state["review-day"] = 0


def _approval(svc: NutriCartService, view: SessionView) -> None:
    unopened = sum(not flag.reviewed for flag in view.flags)
    if view.approved:
        st.success(
            f"Approved version {view.current.number}. Your shopping list is ready.",
            icon="✅",
        )
        if st.button("Continue to shopping", key="continue-shopping"):
            st.session_state["next_tab"] = "3 · Shopping & export"
            st.rerun()
        return
    left, right = st.columns([3, 1])
    left.write(
        f"{len(view.flags)} recipe(s) flagged for a second look, {unopened} not yet reviewed."
        if view.flags
        else "No recipe is flagged for a second look."
    )
    ready = not view.approval_blockers and not st.session_state.get("stale_intake", False)
    for blocker in view.approval_blockers:
        st.caption(blocker)
    if unopened:
        left.button(
            "Review flagged meals", key="review-flagged", type="primary", on_click=_review_flagged
        )
    if right.button(
        "Approve and continue",
        key="approve",
        type="primary" if ready else "secondary",
        disabled=not ready,
        width="stretch",
    ):
        try:
            svc.approve(view.id, expected_version=view.current.number)
            st.session_state["next_tab"] = "3 · Shopping & export"
            st.rerun()
        except NutriCartError as exc:
            st.error(plain(exc.message))


def _chat(svc: NutriCartService, view: SessionView, mode: Mode) -> None:
    st.subheader("Revise in conversation")
    for turn in view.conversation:
        with st.chat_message("user"):
            st.write(plain(turn.message))
        with st.chat_message("assistant"):
            _answer(turn.reply, turn.outcomes)
    if (last := st.session_state.get("turn")) is not None and last.needs_live:
        with st.chat_message("assistant"):
            st.write(plain(last.reply))
    suggestions = svc.suggestions(view.note or "")
    if suggestions:
        st.caption(
            "Suggestions from the scenario script"
            + (" (recorded for offline mode)" if mode == "offline" else "")
        )
        columns = st.columns(min(3, len(suggestions)))
        for index, text in enumerate(suggestions):
            if columns[index % len(columns)].button(text, key=f"chip-{index}"):
                _ask(svc, view, text)
    if message := st.chat_input(
        "Ask for a change, or why a recipe was chosen",
        disabled=mode == "offline" or st.session_state.get("stale_intake", False),
    ):
        _ask(svc, view, message)


def _answer(reply: str, outcomes: Sequence[ToolOutcome]) -> None:
    st.write(plain(reply))
    actions = [outcome for outcome in outcomes if outcome.status != "explained"]
    if actions:
        st.caption(
            "Actions: "
            + "; ".join(
                f"{plain(outcome.action.kind.replace('_', ' '))}, {outcome.status}"
                for outcome in actions
            )
        )
    facts = [fact for outcome in outcomes for fact in outcome.facts]
    if facts:
        with st.expander("Plan facts behind this answer"):
            for fact in facts:
                st.write(f"- {plain(fact)}")


def _cards(svc: NutriCartService, view: SessionView) -> None:
    plan = view.current.result.plan
    if plan is None:
        return
    st.subheader("Your week")
    overview: list[dict[str, str]] = []
    for day in sorted({meal.day for meal in plan.slots}):
        row = {"Day": str(day)}
        row.update(
            {
                meal.slot.capitalize(): _title(svc, view, meal.recipe_id)
                for meal in plan.slots
                if meal.day == day
            }
        )
        overview.append(row)
    st.dataframe(overview, hide_index=True, width="stretch")
    order = st.radio("Meal view", ("By day", "Needs review"), horizontal=True, key="meal-view")
    day_filter = st.selectbox(
        "Show day",
        list(range(8)),
        format_func=lambda day: "All days" if day == 0 else f"Day {day}",
        key="review-day",
    )
    st.caption(f"{len(view.flags)} meals flagged in total; every finding is available below.")
    flags = {(flag.day, flag.slot): flag for flag in view.flags}
    locked = {(ref.day, ref.slot) for ref in view.locked}
    meals = sorted(
        plan.slots,
        key=lambda m: (
            ((m.day, m.slot) not in flags) if order == "Needs review" else False,
            m.day,
            _SLOTS.index(m.slot),
        ),
    )
    if order == "Needs review" and not any(
        not flag.reviewed and (not day_filter or flag.day == day_filter) for flag in view.flags
    ):
        st.success("No meals need review in this view.")
        st.button("Show all meals", on_click=_show_all_meals)
    for meal in meals:
        if day_filter and meal.day != day_filter:
            continue
        if order == "Needs review" and (
            (meal.day, meal.slot) not in flags or flags[(meal.day, meal.slot)].reviewed
        ):
            continue
        key = f"{meal.day}-{meal.slot}"
        flag = flags.get((meal.day, meal.slot))
        title = _title(svc, view, meal.recipe_id)
        with st.container(border=True):
            mark = "🚩 " if flag is not None and not flag.reviewed else ""
            lock = " 🔒" if (meal.day, meal.slot) in locked else ""
            st.markdown(f"{mark}**{plain(meal_name(meal.day, meal.slot))}**{lock}: {plain(title)}")
            if flag is not None:
                st.caption(
                    ("Reviewed: " if flag.reviewed else "Needs review: ")
                    + "; ".join(_FLAG_TEXT[reason] for reason in flag.reasons)
                )
            recipe = _recipe(svc, view, meal.recipe_id)
            if recipe is not None:
                nutrients = svc.meal_nutrients(recipe, meal.scale)
                people = view.current.result.profile.servings if view.current.result.profile else 1
                st.caption(
                    f"{meal.scale} servings per person · {people} people "
                    f"· {nutrients.kcal:.0f} kcal and {nutrients.protein_g:.1f} "
                    f"g protein per person"
                )
                with st.expander(f"Ingredients for {meal_name(meal.day, meal.slot)}"):
                    for line, amount in meal_amounts(meal, recipe, people):
                        st.write(
                            f"{plain(line.name)}: {format_quantity(amount.quantize(_HUNDREDTH))} "
                            f"{plain(line.unit)} for the household"
                        )
            if (
                flag is not None
                and not flag.reviewed
                and st.button(f"Mark {meal_name(meal.day, meal.slot)} reviewed", key=f"seen-{key}")
            ):
                svc.mark_reviewed(
                    view.id, meal.day, meal.slot, expected_version=view.current.number
                )
                st.rerun()
            with st.expander(f"Change {meal_name(meal.day, meal.slot)}"):
                swap, others = st.columns(2)
                keep = st.container()
                if swap.button(
                    f"Replace {meal_name(meal.day, meal.slot)} automatically", key=f"swap-{key}"
                ):
                    _act(svc, view, SwapRecipe(day=meal.day, slot=meal.slot))
                showing = st.session_state.get("alternatives") == key
                if others.button(
                    f"Hide {meal_name(meal.day, meal.slot)} alternatives"
                    if showing
                    else f"Choose replacement for {meal_name(meal.day, meal.slot)}",
                    key=f"alt-{key}",
                ):
                    st.session_state["alternatives"] = None if showing else key
                    st.rerun()
                is_locked = (meal.day, meal.slot) in locked
                if keep.button(
                    f"{'Unlock' if is_locked else 'Lock'} {meal_name(meal.day, meal.slot)}",
                    key=f"lock-{key}",
                ):
                    if is_locked:
                        svc.unlock(
                            view.id, meal.day, meal.slot, expected_version=view.current.number
                        )
                        st.rerun()
                    _act(svc, view, LockRecipe(day=meal.day, slot=meal.slot))
                if showing:
                    _alternatives(svc, view, meal)
                recipe = _recipe(svc, view, meal.recipe_id)
                if recipe is not None:
                    names = sorted({line.name for line in recipe.ingredients})
                    pick, remove = st.columns([3, 1])
                    chosen = pick.selectbox(
                        f"Ingredient in {meal_name(meal.day, meal.slot)}", names, key=f"pick-{key}"
                    )
                    if (
                        remove.button(f"Remove or substitute {chosen}", key=f"remove-{key}")
                        and chosen
                    ):
                        _act(
                            svc,
                            view,
                            RemoveIngredient(day=meal.day, slot=meal.slot, ingredient=chosen),
                        )


def _alternatives(svc: NutriCartService, view: SessionView, meal: PlannedMeal) -> None:
    """The planner's next-best safe recipes for one meal, each with why it ranks there."""
    options = svc.alternatives(view.id, meal.day, meal.slot)
    if not options:
        st.caption("No other safe recipe is ranked for this meal.")
        return
    for option in options:
        left, right = st.columns([5, 1])
        left.markdown(f"**{plain(_title(svc, view, option.recipe_id))}**  \n{_why(option)}")
        recipe = _recipe(svc, view, option.recipe_id)
        if recipe is not None:
            nutrients = svc.meal_nutrients(recipe, Decimal(1))
            left.caption(
                f"Per recipe serving: {nutrients.kcal} kcal, "
                f"{nutrients.protein_g} g protein. Final portions are rechecked."
            )
        with left.expander("Ranking diagnostics"):
            st.write(
                f"Score {option.score:.2f}; nutrient fit {option.nutrient_fit:.2f}; "
                f"relevance {option.cross_encoder:.2f}"
            )
        if right.button("Choose this recipe", key=f"use-{meal.day}-{meal.slot}-{option.recipe_id}"):
            st.session_state["alternatives"] = None
            _act(svc, view, SwapRecipe(day=meal.day, slot=meal.slot, recipe_id=option.recipe_id))


def _why(option: RankedRecipe) -> str:
    """The reranker's signals, in words."""
    parts = ["Passed recipe filtering; portions and the whole week are checked again when selected"]
    if option.matched:
        likes = ", ".join(RECIPE_TAG_LABELS[tag].lower() for tag in sorted(option.matched))
        parts.append(f"matches: {plain(likes)}")
    return " · ".join(parts)


def _versions(svc: NutriCartService, view: SessionView) -> None:
    for version in reversed(view.versions):
        result = version.result
        with st.expander(
            f"Version {version.number}: {version.cause} ({result.status})",
            expanded=version.number == view.current.number,
        ):
            if (
                version.number != view.current.number
                and version.result.plan is not None
                and st.button(
                    f"Restore meals from version {version.number}",
                    key=f"restore-{version.number}",
                    disabled=st.session_state.get("stale_intake", False),
                )
            ):
                svc.restore(view.id, version.number, expected_version=view.current.number)
                st.rerun()
            diff = version.diff
            if diff is None:
                st.write("The first proposal.")
                continue
            for change in diff.meals:
                before = _title(svc, view, change.before) if change.before else "nothing"
                after = _title(svc, view, change.after) if change.after else "nothing (skipped)"
                st.write(
                    f"- {plain(meal_name(change.day, change.slot))}: "
                    f"{plain(before)} → {plain(after)}; portions {change.before_scale} "
                    f"→ {change.after_scale}"
                )
            if diff.items_added:
                st.write("List adds: " + plain(", ".join(diff.items_added)))
            if diff.items_removed:
                st.write("List drops: " + plain(", ".join(diff.items_removed)))
            if diff.before is not None and diff.after is not None:
                st.write(
                    f"Average day: {diff.before.kcal} → {diff.after.kcal} kcal, "
                    f"protein {diff.before.protein_g} → {diff.after.protein_g} g."
                )
            for detail in diff.details:
                st.write(plain(detail))
            if not (diff.meals or diff.items_added or diff.items_removed or diff.details):
                st.write(
                    "Meal content is unchanged. See the version reason "
                    "for review or shopping updates."
                )


def _ask(svc: NutriCartService, view: SessionView, message: str) -> None:
    try:
        turn = _timed(
            "Revising",
            "answered",
            partial(svc.revise, view.id, message, expected_version=view.current.number),
        )
    except NutriCartError as exc:
        st.error(plain(exc.message))
        return
    _remember(turn)


def _act(svc: NutriCartService, view: SessionView, action: PlanAction) -> None:
    if st.session_state.get("stale_intake", False):
        st.warning("Return to the active intake before changing this plan.")
        return
    _remember(
        _timed(
            "Re-planning",
            "updated",
            partial(svc.apply, view.id, action, expected_version=view.current.number),
        )
    )


def _timed[T](doing: str, done: str, work: Callable[[], T]) -> T:
    """Run ``work`` under one line that names the stage running now, and keep the time.

    The service runs on a worker thread and reports each step as it starts; this thread
    rewrites the line ("Ranking the safe recipes… 2.3 s") until it ends, then leaves the
    final time, with the stages it went through folded underneath. Errors are raised here,
    as if ``work`` ran inline.
    """
    steps: list[str] = []

    def run() -> T:
        with step_listener(steps.append):
            return work()

    started = time.perf_counter()
    with st.status(f"{doing}…", expanded=False) as box, ThreadPoolExecutor(1) as pool:
        lines = st.empty()
        future = pool.submit(run)
        while not wait([future], timeout=_TICK_S).done:
            now = _stage_name(steps[-1]) if steps else doing
            box.update(label=f"{now}… {time.perf_counter() - started:.1f} s")
            lines.markdown(_stages(steps, running=True))
        elapsed = time.perf_counter() - started
        try:
            value = future.result()
        except Exception:
            box.update(label=f"{doing} failed after {elapsed:.1f} s", state="error")
            raise
        lines.markdown(_stages(steps, running=False))
        box.update(label=f"{done.capitalize()} in {elapsed:.1f} s", state="complete")
    st.session_state["elapsed"] = (done, elapsed)
    return value


def _stages(steps: Sequence[str], *, running: bool) -> str:
    """Each stage once, in the order first reached; the one running now is marked pending.

    Retrieval, filtering and ranking repeat for every meal slot, so a stage can come back.
    """
    names = [_stage_name(step) for step in steps]
    if not names:
        return "Starting…" if running else ""
    current = names[-1] if running else None
    return "\n".join(f"- {'…' if name == current else '✓'} {name}" for name in dict.fromkeys(names))


def _stage_name(step: str) -> str:
    return _STAGE_NAMES.get(step) or _AGENT_STAGE.format(
        step.removeprefix("agent.").replace("_", " ")
    )


def _remember(turn: TurnResult) -> None:
    st.session_state["turn"] = turn
    st.rerun()


def _recipe(svc: NutriCartService, view: SessionView, recipe_id: str) -> Recipe | None:
    variants = {variant.id: variant for variant in view.variants}
    return variants.get(recipe_id) or svc.recipes.get(recipe_id)


def _title(svc: NutriCartService, view: SessionView, recipe_id: str) -> str:
    recipe = _recipe(svc, view, recipe_id)
    return recipe.title if recipe is not None else recipe_id


def _profile(result: PlanResult) -> None:
    profile = result.profile
    if profile is None:
        st.write("The note could not be turned into a profile.")
        return
    allergens = ", ".join(ALLERGEN_LABELS[a] for a in sorted(profile.allergens)) or "none"
    macros = profile.macro_targets
    rows = [
        ("People per meal", str(profile.servings)),
        ("Energy per person", f"{profile.kcal_per_day} kcal a day"),
        ("Diet", DIET_LABELS[profile.diet]),
        ("Allergens", allergens),
        ("Also excluded", ", ".join(sorted(profile.exclusions)) or "none"),
        (
            "Preferences (rank only)",
            ", ".join(RECIPE_TAG_LABELS[tag] for tag in sorted(profile.preferences)) or "none",
        ),
        (
            "Meals",
            ", ".join(
                f"{slot}: {profile.meal_slots[slot]} days"
                for slot in _SLOTS
                if profile.meal_slots.get(slot)
            ),
        ),
        (
            "Macronutrients",
            f"protein {macros.protein_pct}%, fat {macros.fat_pct}%, carbohydrate {macros.carb_pct}%"
            if macros is not None
            else "not set",
        ),
    ]
    st.dataframe(
        [{"Field": field, "Value": value} for field, value in rows],
        hide_index=True,
        width="stretch",
    )
    for question in profile.ambiguities:
        st.warning(plain(question))


def _recipes(svc: NutriCartService, result: PlanResult, view: SessionView | None) -> None:
    recipes = {**svc.recipes, **({v.id: v for v in view.variants} if view else {})}
    if result.plan is not None:
        st.subheader("The week")
        st.dataframe(
            [
                {
                    "Day": meal.day,
                    "Meal": meal.slot,
                    "Recipe": recipes[meal.recipe_id].title,
                    "Servings per person": float(meal.scale),
                }
                for meal in sorted(result.plan.slots, key=lambda m: (m.day, _SLOTS.index(m.slot)))
            ],
            hide_index=True,
            width="stretch",
        )
        _ingredients(result, recipes)
    st.subheader("Rejected by the safety check")
    if not result.rejected:
        st.write("No retrieved recipe was unsafe for this profile.")
        return
    st.dataframe(
        [
            {
                "Recipe": recipes[violation.recipe_id].title,
                "Ingredient": violation.ingredient,
                "Rule": violation.rule,
                "Why (knowledge-graph path)": " → ".join(violation.kg_path),
            }
            for violation in result.rejected
        ],
        hide_index=True,
        width="stretch",
    )


def _ingredients(result: PlanResult, recipes: Mapping[str, Recipe]) -> None:
    """One meal's ingredients, in the amounts the household eats, as the list counts them."""
    if result.plan is None or result.profile is None:
        return
    servings = result.profile.servings
    meals = sorted(result.plan.slots, key=lambda m: (m.day, _SLOTS.index(m.slot)))
    st.subheader("Ingredients")
    meal = st.selectbox(
        "Meal",
        meals,
        format_func=lambda m: f"{meal_name(m.day, m.slot)}: {recipes[m.recipe_id].title}",
        key="ingredients-meal",
    )
    recipe = recipes[meal.recipe_id]
    people = "person" if servings == 1 else "people"
    st.caption(
        f"For {servings} {people} at {format_quantity(meal.scale)} serving(s) each. "
        f"The recipe as written serves {recipe.servings}."
    )
    st.dataframe(
        [
            {
                "Ingredient": line.name,
                "Amount": f"{format_quantity(amount.quantize(_HUNDREDTH))} {line.unit}",
                "As written": f"{format_quantity(line.quantity)} {line.unit}",
            }
            for line, amount in meal_amounts(meal, recipe, servings)
        ],
        hide_index=True,
        width="stretch",
    )


def _select_day(day: int) -> None:
    st.session_state["meal-view"] = "By day"
    st.session_state["review-day"] = day
    st.session_state["next_tab"] = "2 · Review week"


def _nutrition(svc: NutriCartService, result: PlanResult) -> None:
    plan = result.plan
    if plan is None:
        st.write("No week was planned.")
        return
    st.caption("All nutrition values are per person for the planned meals, not household totals.")
    st.dataframe(svc.nutrition_comparison(result), hide_index=True, width="stretch")
    totals = plan.totals
    columns = st.columns(4)
    columns[0].metric("Energy, average day", f"{totals.kcal} kcal")
    columns[1].metric("Protein", f"{totals.protein_g} g")
    columns[2].metric("Fat", f"{totals.fat_g} g")
    columns[3].metric("Carbohydrate", f"{totals.carb_g} g")
    if plan.days:
        st.subheader("Energy per day against its target")
        st.bar_chart(
            {
                "Day": [f"Day {day.day}" for day in plan.days],
                "Planned kcal": [float(day.totals.kcal) for day in plan.days],
                "Target kcal": [float(day.target_kcal) for day in plan.days],
            },
            x="Day",
            y=["Planned kcal", "Target kcal"],
            stack=False,
        )
    with st.expander("Review the meals behind a daily total"):
        for day in plan.days:
            st.button(
                f"Review Day {day.day} meals",
                key=f"nutrition-day-{day.day}",
                on_click=_select_day,
                args=(day.day,),
            )
    if plan.deviations:
        st.subheader("Outside tolerance")
        st.dataframe(
            [
                {
                    "Scope": deviation.scope,
                    "Nutrient": deviation.nutrient,
                    "Target": float(deviation.target),
                    "Planned": float(deviation.actual),
                }
                for deviation in plan.deviations
            ],
            hide_index=True,
            width="stretch",
        )
    else:
        st.write("Every day and the average day's macronutrients are within tolerance.")
    st.caption(f"Repair rounds: {plan.repair_rounds}.")


def _trace(spans: Sequence[Mapping[str, JsonValue]]) -> None:
    if not spans:
        st.write("No trace is held for this run: tracing is off or the run is too old.")
        return
    steps = [span for span in spans if span.get("step") in ("run", "turn") or _is_step(span)]
    st.subheader("Steps")
    st.dataframe(
        [
            {
                "Step": str(span.get("step", "")).removeprefix("step."),
                "Duration (ms)": span.get("duration_ms"),
                "Status": span.get("status"),
                "Error code": span.get("error_code") or "",
            }
            for span in sorted(steps, key=lambda span: str(span.get("started_at", "")))
        ],
        hide_index=True,
        width="stretch",
    )
    calls = [span for span in spans if not (span.get("step") in ("run", "turn") or _is_step(span))]
    if calls:
        st.subheader("External calls")
        counts = Counter(str(span.get("step")) for span in calls)
        hits = Counter(
            str(span.get("step"))
            for span in calls
            if isinstance(attributes := span.get("attributes"), dict)
            and attributes.get("nutricart.cache.hit") is True
        )
        st.dataframe(
            [
                {"Call": name, "Count": count, "Answered from fixtures or cache": hits[name]}
                for name, count in sorted(counts.items())
            ],
            hide_index=True,
            width="stretch",
        )
    _recoveries(calls)


def _recoveries(calls: Sequence[Mapping[str, JsonValue]]) -> None:
    """Each injected fault and retry, in order, and whether its call recovered."""
    rows: list[dict[str, JsonValue]] = []
    for span in sorted(calls, key=lambda span: str(span.get("started_at", ""))):
        events = span.get("events")
        for event in events if isinstance(events, list) else ():
            if not isinstance(event, dict) or event.get("name") not in _RECOVERY_EVENTS:
                continue
            attributes = event.get("attributes")
            fields = attributes if isinstance(attributes, dict) else {}
            rows.append(
                {
                    "Call": span.get("step"),
                    "Event": _RECOVERY_EVENTS[str(event.get("name"))],
                    "Error code": fields.get("error_code") or "",
                    "Wait (s)": fields.get("delay_s"),
                    "Call recovered": span.get("status") != "error",
                }
            )
    if rows:
        st.subheader("Faults and retries")
        st.dataframe(rows, hide_index=True, width="stretch")


def _is_step(span: Mapping[str, JsonValue]) -> bool:
    return str(span.get("step", "")).startswith("step.")


main()
