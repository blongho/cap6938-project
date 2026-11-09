# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Profile confirmation before planning, preserving the original synthetic intake note."""

import streamlit as st
from pydantic import ValidationError

from nutricart.domain.errors import ParseError
from nutricart.domain.models import ClarifyingAnswer, ClientProfile
from nutricart.domain.vocabulary import ALLERGEN_LABELS, DIET_LABELS, RECIPE_TAG_LABELS
from nutricart.interfaces.ui.text import plain
from nutricart.service import NutriCartService


def confirm_profile(svc: NutriCartService, note: str) -> ClientProfile | None:
    """Return a validated user-confirmed profile only after explicit form submission."""
    prepared = st.session_state.get("prepared_profile")
    if prepared is None or prepared[0] != note:
        if st.session_state.get("intake_question_note") == note:
            _clarification(svc, note, st.session_state["intake_question"])
        return None
    profile: ClientProfile = prepared[1]
    st.subheader("Confirm profile")
    st.caption(
        "Compare these fields with the original note. Field provenance is unavailable; "
        "verify defaults and interpretations before planning."
    )
    if profile.ambiguities:
        _clarification(svc, note, "; ".join(profile.ambiguities))
        return None
    with st.form("confirmed-profile"):
        people = st.number_input(
            "People per meal", min_value=1, max_value=8, value=profile.servings
        )
        energy = st.number_input(
            "Daily energy target per person (kcal)",
            min_value=1000,
            max_value=4000,
            value=profile.kcal_per_day,
        )
        diet = st.selectbox(
            "Diet",
            list(DIET_LABELS),
            index=list(DIET_LABELS).index(profile.diet),
            format_func=lambda value: DIET_LABELS[value],
        )
        allergens = st.multiselect(
            "Food allergens",
            list(ALLERGEN_LABELS),
            default=sorted(profile.allergens),
            format_func=lambda value: ALLERGEN_LABELS[value],
        )
        exclusions = st.text_input(
            "Other foods to exclude (comma separated)", value=", ".join(sorted(profile.exclusions))
        )
        preferences = st.multiselect(
            "Preferences (rank recipes; do not exclude others)",
            list(RECIPE_TAG_LABELS),
            default=sorted(profile.preferences),
            format_func=lambda value: RECIPE_TAG_LABELS[value],
        )
        slots = {
            slot: st.number_input(
                f"Days with {slot}", min_value=0, max_value=7, value=profile.meal_slots.get(slot, 0)
            )
            for slot in ("breakfast", "lunch", "dinner", "snack")
        }
        covers = st.checkbox(
            "These meals cover the person's entire daily intake", value=profile.meals_cover_day
        )
        macros = profile.macro_targets
        use_macros = st.checkbox("Set macronutrient targets", value=macros is not None)
        protein = st.number_input(
            "Protein target (%)",
            min_value=0,
            max_value=100,
            value=macros.protein_pct if macros else 20,
        )
        fat = st.number_input(
            "Fat target (%)", min_value=0, max_value=100, value=macros.fat_pct if macros else 30
        )
        carbs = st.number_input(
            "Carbohydrate target (%)",
            min_value=0,
            max_value=100,
            value=macros.carb_pct if macros else 50,
        )
        submitted = st.form_submit_button("Confirm profile and generate plan", type="primary")
    if not submitted:
        return None
    try:
        values = profile.model_dump() | {
            "servings": people,
            "kcal_per_day": energy,
            "diet": diet,
            "allergens": allergens,
            "exclusions": [v.strip() for v in exclusions.split(",") if v.strip()],
            "preferences": preferences,
            "meal_slots": {
                slot: days for slot, days in slots.items() if days or slot in profile.meal_slots
            },
            "meals_cover_day": covers,
            "macro_targets": {"protein_pct": protein, "fat_pct": fat, "carb_pct": carbs}
            if use_macros
            else None,
        }
        return ClientProfile.model_validate(values)
    except ValidationError as exc:
        for error in exc.errors():
            st.error(f"{' → '.join(str(v) for v in error['loc'])}: {error['msg']}")
        return None


def parse_for_review(svc: NutriCartService, note: str) -> None:
    """Keep clarification questions actionable even before a profile can be constructed."""
    answers = st.session_state.get("profile_answers", [])
    try:
        profile = svc.parse_intake(note, answers)
    except ParseError as exc:
        st.session_state["intake_question_note"] = note
        st.session_state["intake_question"] = " ".join(
            [exc.message, *(message for messages in exc.errors.values() for message in messages)]
        )
    else:
        st.session_state["prepared_profile"] = (note, profile)
        st.session_state.pop("intake_question_note", None)
        st.session_state.pop("intake_question", None)


def _clarification(svc: NutriCartService, note: str, question: str) -> None:
    answers: list[ClarifyingAnswer] = st.session_state.get("profile_answers", [])
    st.warning(plain(question))
    exhausted = len(answers) >= svc.settings.intake.max_clarification_rounds
    if exhausted:
        st.info(
            "These answers have not settled the intake. Edit the original note and review it again."
        )
    with st.form("clarify-profile"):
        answer = st.text_area(
            "Clarify the intake", max_chars=1000, help="The original note stays unchanged."
        )
        submitted = st.form_submit_button(
            "Apply clarification", disabled=svc.settings.mode == "offline" or exhausted
        )
    if svc.settings.mode == "offline":
        st.info(
            "This recorded example needs clarification. Choose a complete recorded example "
            "or use configured live mode to interpret an answer."
        )
    if submitted and answer.strip():
        st.session_state["profile_answers"] = [
            *answers,
            ClarifyingAnswer(question=question[:1000], answer=answer.strip()),
        ]
        parse_for_review(svc, note)
        st.rerun()
