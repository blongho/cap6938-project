# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The demo: an intake note in, a checked week and its shopping list out.

Run it with ``uv run nox -s demo`` or ``nutricart-demo``. It calls the application service
and only presents what comes back: every number, match and status is the service's. Text
that came from a note or a model is shown escaped, never as markdown, so a note cannot
inject links or formatting into the page.
"""

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Final, get_args

import streamlit as st
from pydantic import JsonValue

from nutricart.config import load_settings
from nutricart.domain.errors import ConfigError, NutriCartError
from nutricart.domain.models import MealType, Mode, PlanResult
from nutricart.domain.vocabulary import ALLERGEN_LABELS, DIET_LABELS
from nutricart.service import NutriCartService
from nutricart.shopping.units import format_quantity

_TITLE: Final = "NutriCart"
_DISCLAIMER: Final = (
    "Research prototype. NutriCart drafts plans for a registered dietitian to review. "
    "It is not a medical device, and it works on synthetic data only."
)
_STORE_NOTICE: Final = (
    "Uses the Kroger public API. Not affiliated with or endorsed by Kroger. "
    "Check each product's label for allergens: a store product's recipe can differ from "
    "the ingredient NutriCart checked."
)
_OFFLINE_PRODUCTS: Final = (
    "Offline mode: these are invented products in the store's format, not real listings."
)
_STATUS: Final[Mapping[str, tuple[str, str]]] = {
    "ok": ("✅", "Plan ready"),
    "needs_clarification": ("❓", "Needs clarification"),
    "infeasible": ("⛔", "No safe plan meets the targets"),
    "error": ("⚠️", "Planning failed"),
}
_MARKDOWN: Final = re.compile(r"([\\`*_{}\[\]()#+\-.!|<>~$])")
_SLOTS: Final[tuple[MealType, ...]] = get_args(MealType)
_PREVIEW: Final = 70


def plain(text: str) -> str:
    """``text`` with every markdown character escaped, so it renders as written."""
    return _MARKDOWN.sub(r"\\\1", text)


@st.cache_resource(show_spinner=False)
def service(mode: Mode | None) -> NutriCartService:
    """One service per mode for the life of the server; ``None`` is the configured mode."""
    return NutriCartService(load_settings(mode=mode))


def main() -> None:
    """Draw the page."""
    st.set_page_config(page_title=_TITLE, page_icon="🥗", layout="wide")
    st.title(_TITLE)
    st.caption(_DISCLAIMER)

    default = service(None)
    modes: tuple[Mode, ...] = get_args(Mode)
    with st.sidebar:
        st.header("Intake note")
        notes = {note.id: note.note for note in default.example_notes()}
        scenario = st.selectbox(
            "Example note",
            options=list(notes),
            format_func=lambda key: f"{key}: {_preview(notes[key])}",
            help="Development notes from the benchmark. Offline mode replays their parses.",
        )
        if st.session_state.get("loaded_scenario") != scenario:
            st.session_state["note"] = notes[scenario]
            st.session_state["loaded_scenario"] = scenario
        note = st.text_area("Note", key="note", height=220)
        mode = st.radio(
            "Mode",
            options=modes,
            index=modes.index(default.settings.mode),
            horizontal=True,
            help="Offline replays committed fixtures and needs no keys or network.",
        )
        generate = st.button("Generate plan", type="primary", width="stretch")
        if (fallback := default.settings.fallback) is not None:
            st.info(
                f"Running {default.settings.mode}: {fallback.requested} mode needs "
                f"{', '.join(fallback.missing)}."
            )

    if generate:
        st.session_state.pop("result", None)
        try:
            chosen = service(mode if mode != default.settings.mode else None)
            with st.spinner("Planning…"):
                st.session_state["result"] = (chosen.plan(note), mode)
        except ConfigError as exc:
            st.error(f"{plain(exc.message)} Missing or invalid: {', '.join(sorted(exc.errors))}.")
        except NutriCartError as exc:
            st.error(plain(exc.message))

    stored = st.session_state.get("result")
    if stored is None:
        st.info("Pick an example note or write one, then choose **Generate plan**.")
        return
    result, used_mode = stored
    _show(service(used_mode if used_mode != default.settings.mode else None), result, used_mode)


def _show(svc: NutriCartService, result: PlanResult, mode: Mode) -> None:
    icon, label = _STATUS[result.status]
    headline = f"{icon} **{label}** · trace `{result.trace_id}`"
    if result.status == "ok":
        st.success(headline)
    elif result.status == "needs_clarification":
        st.warning(headline)
    else:
        st.error(headline)
    if result.clarification:
        st.write(plain(result.clarification))
    for detail in result.details:
        st.write(f"- {plain(detail)}")
    for warning in result.warnings:
        st.warning(plain(warning))
    if result.error_code is not None and result.status == "error":
        st.caption(f"Error code `{result.error_code.value}`. Quote the trace id if you report it.")

    tabs = st.tabs(["Profile", "Recipes", "Nutrition", "Shopping list", "Trace"])
    with tabs[0]:
        _profile(result)
    with tabs[1]:
        _recipes(svc, result)
    with tabs[2]:
        _nutrition(result)
    with tabs[3]:
        _shopping(svc, result, mode)
    with tabs[4]:
        _trace(svc.trace(result.trace_id))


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


def _recipes(svc: NutriCartService, result: PlanResult) -> None:
    recipes = svc.recipes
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


def _nutrition(result: PlanResult) -> None:
    plan = result.plan
    if plan is None:
        st.write("No week was planned.")
        return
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


def _shopping(svc: NutriCartService, result: PlanResult, mode: Mode) -> None:
    shopping_list = result.shopping_list
    if shopping_list is None:
        st.write("A shopping list is made only for a plan that passed every check.")
        return
    matches = {m.item: m for m in result.commerce.matches} if result.commerce else {}
    if result.commerce is not None:
        matched = sum(match.matched for match in result.commerce.matches)
        st.write(f"{matched} of {len(shopping_list.items)} items matched to a store product.")
        if mode == "offline":
            st.info(_OFFLINE_PRODUCTS)
        st.caption(_STORE_NOTICE)
    rows = []
    for item in shopping_list.items:
        match = matches.get(item)
        rows.append(
            {
                "Item": item.name,
                "Quantity": format_quantity(item.quantity),
                "Unit": item.unit,
                "Product": match.description if match and match.matched else "",
                "Size": match.size if match and match.size else "",
                "Packages": match.packages if match and match.packages else None,
                "Confidence": round(match.confidence, 2) if match and match.matched else None,
            }
        )
    st.dataframe(rows, hide_index=True, width="stretch")
    st.download_button(
        "Download the list (CSV)",
        data=svc.shopping_csv(result),
        file_name="nutricart-shopping-list.csv",
        mime="text/csv",
    )


def _trace(spans: Sequence[Mapping[str, JsonValue]]) -> None:
    if not spans:
        st.write("No trace is held for this run: tracing is off or the run is too old.")
        return
    steps = [span for span in spans if span.get("step") == "run" or _is_step(span)]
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
    calls = [span for span in spans if not (span.get("step") == "run" or _is_step(span))]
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


def _is_step(span: Mapping[str, JsonValue]) -> bool:
    return str(span.get("step", "")).startswith("step.")


def _preview(note: str) -> str:
    flat = " ".join(note.split())
    return flat if len(flat) <= _PREVIEW else f"{flat[: _PREVIEW - 1]}…"


main()
