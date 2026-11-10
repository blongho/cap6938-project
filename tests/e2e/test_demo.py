# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Offline UX journeys: intake confirmation, safe revision, shopping and approved export."""

import re
import time
from collections.abc import Sequence
from pathlib import Path

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from tests.conftest import PROJECT_ROOT

APP = PROJECT_ROOT / "src" / "nutricart" / "interfaces" / "ui" / "streamlit_app.py"
BUDGET_S = 15.0


@pytest.fixture
def demo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AppTest:
    monkeypatch.setenv("NUTRICART_MODE", "offline")
    monkeypatch.setenv("NUTRICART_PATHS__TRACES_DIR", str(tmp_path / "traces"))
    st.cache_resource.clear()
    app = AppTest.from_file(str(APP), default_timeout=60).run()
    assert not app.exception
    return app


def click(app: AppTest, label: str) -> None:
    next(button for button in app.button if button.label == label).click().run()
    assert not app.exception


def generate(app: AppTest, note_id: str) -> float:
    app.sidebar.selectbox[0].set_value(note_id).run()
    started = time.perf_counter()
    click(app, "Review intake")
    buttons = [b for b in app.button if b.label == "Confirm profile and generate plan"]
    if buttons:
        buttons[0].click().run()
    assert not app.exception
    return time.perf_counter() - started


def downloads(elements: Sequence[object]) -> list[str]:
    return [str(getattr(element, "label", "")) for element in elements]


def approve(app: AppTest) -> None:
    keys = [b.key for b in app.button if (b.key or "").startswith("seen-")]
    for key in keys:
        assert key is not None
        app.button(key=key).click().run()
        assert not app.exception
    app.button(key="approve").click().run()
    assert not app.exception


def test_invalid_mode_is_explained_without_losing_note(
    demo: AppTest, monkeypatch: pytest.MonkeyPatch
) -> None:
    note = demo.text_area(key="note").value
    monkeypatch.setenv("NUTRICART_CACHE__POLICY", "read_only")
    demo.radio(key="mode").set_value("cached").run()
    assert not demo.exception
    assert any("configuration is invalid" in error.value for error in demo.error)
    assert demo.text_area(key="note").value == note


def test_confirm_generate_review_and_export(demo: AppTest) -> None:
    assert generate(demo, "dev-001") < BUDGET_S
    assert [tab.label for tab in demo.tabs] == [
        "2 · Review week",
        "Nutrition & profile",
        "3 · Shopping & export",
    ]
    assert any("automated checks passed" in success.value for success in demo.success)
    research = next(e for e in demo.sidebar.expander if e.label == "Research tools")
    week = next(df.value for df in research.dataframe if "Recipe" in df.value.columns)
    assert len(week) == 21
    ingredients = next(df.value for df in research.dataframe if "As written" in df.value.columns)
    assert len(ingredients) > 0
    assert any("For 4 people" in c.value for c in research.caption)
    shopping = demo.tabs[2]
    assert any("invented products" in info.value for info in shopping.info)
    assert "Label review" in shopping.dataframe[0].value.columns
    assert "Download the list (CSV)" not in downloads(shopping.get("download_button"))
    approve(demo)
    assert any("**Approved plan**" in success.value for success in demo.success)
    labels = downloads(demo.tabs[2].get("download_button"))
    assert "Download the list (CSV)" in labels
    assert "Download printable meal plan & checklist (HTML)" in labels
    assert demo.button(key="continue-shopping")


def test_profile_is_confirmed_before_a_plan_exists(demo: AppTest) -> None:
    click(demo, "Review intake")
    assert not demo.tabs
    next(n for n in demo.number_input if n.label == "People per meal").set_value(2)
    click(demo, "Confirm profile and generate plan")
    assert demo.session_state["result"][0].profile.servings == 2
    assert demo.session_state["asked_note"] == demo.text_area(key="note").value


def test_ambiguous_note_requires_clarification_before_planning(demo: AppTest) -> None:
    generate(demo, "dev-008")
    assert any("tree nut" in w.value.lower() for w in demo.warning)
    assert not demo.tabs
    assert next(b for b in demo.button if b.label == "Apply clarification").disabled
    assert any("needs clarification" in i.value for i in demo.info)


def test_conflicting_candidate_preserves_previous_plan(demo: AppTest) -> None:
    generate(demo, "dev-001")
    previous = demo.session_state["session"]
    generate(demo, "scenario:conflict")
    assert demo.session_state["session"] == previous
    assert demo.session_state["candidate"].status == "needs_clarification"
    assert any("previous plan has been retained" in w.value for w in demo.warning)
    assert any("legume" in m.value for m in demo.markdown)


def test_fault_recovery_remains_visible_in_research(demo: AppTest) -> None:
    assert generate(demo, "scenario:faults") < BUDGET_S
    assert demo.toggle(key="faults").value
    research = next(e for e in demo.sidebar.expander if e.label == "Research tools")
    assert "Faults and retries" in [h.value for h in research.subheader]
    recoveries = research.dataframe[-1].value
    assert set(recoveries["Event"]) == {"injected fault", "retry"}
    assert set(recoveries["Error code"]) == {"EXTERNAL_RATE_LIMITED", "EXTERNAL_MALFORMED_RESPONSE"}
    assert recoveries["Call recovered"].all()


def test_without_faults_trace_has_no_recovery(demo: AppTest) -> None:
    generate(demo, "dev-001")
    assert "Faults and retries" not in [
        h.value
        for h in next(e for e in demo.sidebar.expander if e.label == "Research tools").subheader
    ]


def test_recorded_revision_and_specific_confirmation(demo: AppTest) -> None:
    generate(demo, "scenario:revision")
    chips = [b.key for b in demo.button if (b.key or "").startswith("chip-")]
    assert len(chips) == 6
    for key in sorted(chips, key=lambda value: int((value or "chip-0").split("-")[1])):
        assert key is not None
        demo.button(key=key).click().run()
        assert not demo.exception
    assert any("remove the peanut allergy" in w.value.lower() for w in demo.warning), [
        [m.value for m in c.markdown] for c in list(demo.chat_message)[-2:]
    ]
    assert len(demo.tabs[0].chat_message) == 12
    assert next(b for b in demo.button if (b.key or "").startswith("confirm-")).label.startswith(
        "Apply:"
    )
    demo.button(key="decline-p1").click().run()
    assert not demo.exception
    assert not any("remove the peanut allergy" in w.value.lower() for w in demo.warning)


def test_choose_replacement_and_undo(demo: AppTest) -> None:
    generate(demo, "dev-001")
    original = demo.session_state["result"][0].plan
    next(b for b in demo.button if (b.key or "").startswith("alt-")).click().run()
    choices = [b for b in demo.button if (b.key or "").startswith("use-")]
    assert 0 < len(choices) <= 3
    choices[0].click().run()
    assert not demo.exception
    assert any("version 2" in s.value for s in demo.success)
    assert demo.session_state["workspace-tab"] == "2 · Review week"
    click(demo, "Undo last change")
    assert any("version 3" in s.value for s in demo.success)
    assert original is not None


def test_explanations_have_clickable_evidence(demo: AppTest) -> None:
    generate(demo, "dev-001")
    demo.button(key="explain-1").click().run()
    assert not demo.exception
    citations = [
        m for m in demo.markdown if re.search(r":gray-badge\[[a-z ]+ [A-Z]\d+\]$", m.value)
    ]
    assert citations
    assert all(m.help for m in citations)
    assert any(e.label.startswith("Evidence:") for e in demo.expander)
    assert any(e.label.startswith("The ") for e in demo.expander)


def test_stale_intake_blocks_export_and_can_return(demo: AppTest) -> None:
    generate(demo, "dev-001")
    approve(demo)
    original = demo.text_area(key="note").value
    assert original is not None
    demo.text_area(key="note").set_value(original + " Changed.").run()
    assert any("earlier intake" in w.value for w in demo.warning)
    assert "Download the list (CSV)" not in downloads(demo.get("download_button"))
    click(demo, "Return to active intake")
    assert demo.text_area(key="note").value == original
    assert "Download the list (CSV)" in downloads(demo.get("download_button"))


def test_offline_llm_comparison_explains_missing_recording(demo: AppTest) -> None:
    # dev-002 has no recorded A0 reply; dev-001 gained one with the A0 run.
    generate(demo, "dev-002")
    assert not any(b.label == "Ask the LLM alone" for b in demo.button)
    assert any("no recorded LLM-only answer" in i.value for i in demo.info)


def test_pantry_edit_requires_new_approval(demo: AppTest) -> None:
    generate(demo, "dev-001")
    approve(demo)
    owned = next(t for t in demo.text_input if t.label.startswith("Already own"))
    owned.set_value("0.1")
    click(demo, "Update owned quantity")
    assert "Download the list (CSV)" not in downloads(demo.get("download_button"))
    assert any("version 2" in s.value for s in demo.success)
    assert demo.session_state["workspace-tab"] == "3 · Shopping & export"


def test_unknown_offline_note_is_not_submitted(demo: AppTest) -> None:
    demo.text_area(key="note").set_value("An unrecorded synthetic note").run()
    assert next(b for b in demo.button if b.label == "Review intake").disabled


def test_failed_replacement_keeps_active_plan(
    demo: AppTest, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nutricart.domain.errors import InvalidInput
    from nutricart.domain.models import ClientProfile, PlanResult
    from nutricart.service import NutriCartService

    generate(demo, "dev-001")
    previous = demo.session_state["session"]

    def fail(self: NutriCartService, profile: ClientProfile) -> PlanResult:
        raise InvalidInput("Synthetic replacement failure.")

    monkeypatch.setattr(NutriCartService, "plan_confirmed", fail)
    click(demo, "Confirm profile and generate plan")
    assert demo.session_state["session"] == previous
    assert any("Synthetic replacement failure" in e.value for e in demo.error)
    assert len(demo.tabs) == 3


def test_expired_session_never_falls_back_to_ungated_download(demo: AppTest) -> None:
    generate(demo, "dev-001")
    approve(demo)
    st.cache_resource.clear()
    demo.run()
    assert not demo.exception
    assert any("session has ended" in w.value for w in demo.warning)
    assert "Download the list (CSV)" not in downloads(demo.get("download_button"))


def test_guided_review_clears_filters_and_moves_to_shopping(demo: AppTest) -> None:
    generate(demo, "dev-001")
    demo.selectbox(key="review-day").set_value(7).run()
    demo.button(key="review-flagged").click().run()
    assert not demo.exception
    assert demo.selectbox(key="review-day").value == 0
    assert demo.radio(key="meal-view").value == "Needs review"
    pending = [b.key for b in demo.button if (b.key or "").startswith("seen-")]
    assert pending
    first = pending[0]
    assert first is not None
    demo.button(key=first).click().run()
    assert first not in [b.key for b in demo.button]
    approve(demo)
    assert demo.session_state["workspace-tab"] == "3 · Shopping & export"
    demo.run()
    assert demo.session_state["workspace-tab"] == "3 · Shopping & export"
    demo.button(key="back-to-review").click().run()
    assert not demo.exception
    assert demo.session_state["workspace-tab"] == "2 · Review week"
    click(demo, "Show all meals")
    assert demo.radio(key="meal-view").value == "By day"
    assert demo.selectbox(key="review-day").value == 0


def test_empty_shopping_filter_keeps_downloads_and_navigation(demo: AppTest) -> None:
    generate(demo, "dev-001")
    approve(demo)
    next(r for r in demo.radio if r.label == "Shopping view").set_value("Already have").run()
    assert not demo.exception
    assert any("No items in this view" in i.value for i in demo.info)
    assert "purchase-item" not in [s.key for s in demo.selectbox]
    assert "Download the list (CSV)" in downloads(demo.get("download_button"))
    assert demo.button(key="back-to-review")


def test_approved_list_goes_to_the_simulated_cart_once(demo: AppTest) -> None:
    generate(demo, "dev-001")
    assert not [b for b in demo.button if b.key == "cart-connect"]
    approve(demo)
    demo.button(key="cart-connect").click().run()
    assert not demo.exception
    demo.button(key="cart-send").click().run()
    assert not demo.exception
    assert any("to the simulated cart" in s.value for s in demo.success)
    demo.button(key="cart-send").click().run()
    assert any("already in the cart" in e.value for e in demo.error)
