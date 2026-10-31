# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The demo runs its scenarios end to end offline, inside the latency budget, without keys."""

import re
import time
from collections.abc import Sequence
from pathlib import Path

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from tests.conftest import PROJECT_ROOT

APP = PROJECT_ROOT / "src" / "nutricart" / "interfaces" / "ui" / "streamlit_app.py"
# The implementation plan's budget for one offline run, end to end.
BUDGET_S = 15.0


@pytest.fixture
def demo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AppTest:
    monkeypatch.setenv("NUTRICART_MODE", "offline")
    monkeypatch.setenv("NUTRICART_PATHS__TRACES_DIR", str(tmp_path / "traces"))
    st.cache_resource.clear()
    app = AppTest.from_file(str(APP), default_timeout=60)
    app.run()
    assert not app.exception
    return app


def generate(app: AppTest, note_id: str) -> float:
    """Pick a note or scenario ("scenario:<id>") and generate its plan; the seconds it took."""
    app.selectbox[0].set_value(note_id).run()
    started = time.perf_counter()
    next(button for button in app.button if button.label == "Generate plan").click().run()
    elapsed = time.perf_counter() - started
    assert not app.exception
    return elapsed


def test_an_invalid_mode_choice_is_explained_not_a_crash(
    demo: AppTest, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NUTRICART_CACHE__POLICY", "read_only")
    demo.radio[0].set_value("cached").run()
    next(button for button in demo.button if button.label == "Generate plan").click().run()
    assert not demo.exception
    [error] = demo.error
    assert error.value.startswith("The configuration is invalid")
    assert "NUTRICART\\_CACHE\\_\\_POLICY" in error.value


def test_scenario_1_plans_lists_and_matches_offline(demo: AppTest) -> None:
    elapsed = generate(demo, "dev-001")

    assert elapsed < BUDGET_S
    assert demo.success[0].icon == "✅"
    assert demo.success[0].value.startswith("**Plan ready**")
    # The stages the run went through stay listed, ticked, under the final time.
    stages = "\n".join(md.value for md in demo.markdown)
    assert "✓ Reading the note" in stages
    assert "✓ Matching store products and prices" in stages
    # The headline keeps how long the run took, which the page counted while it ran.
    shown = re.search(r"planned in (\d+\.\d) s", demo.success[0].value)
    assert shown is not None
    assert float(shown.group(1)) <= elapsed + 0.1
    assert [tab.label for tab in demo.tabs] == [
        "Review",
        "Profile",
        "Recipes",
        "Nutrition",
        "Shopping list",
        "LLM only",
        "Explanation",
        "Versions",
        "Trace",
    ]
    week = demo.tabs[2].dataframe[0].value
    assert len(week) == 21
    # The first meal's ingredients, for a household of four.
    ingredients = demo.tabs[2].dataframe[1].value
    assert list(ingredients.columns) == ["Ingredient", "Amount", "As written"]
    assert len(ingredients) > 0
    assert any("For 4 people" in caption.value for caption in demo.tabs[2].caption)
    shopping = demo.tabs[4]
    assert any("items matched to a store product" in md.value for md in shopping.markdown)
    assert any("invented products" in info.value for info in shopping.info)
    assert [header.value for header in shopping.subheader] == ["To buy", "Check the pantry"]
    assert any("Demo Market" in md.value for md in shopping.markdown)
    assert any(md.value.startswith("**Estimated cost:** $") for md in shopping.markdown)
    assert list(shopping.dataframe[0].value.columns) == [
        "Item",
        "Needed",
        "Buy",
        "Price",
        "Product",
        "Confidence",
    ]
    # Export waits for approval; only the note with its changes can be taken before it.
    assert any("approve the plan" in info.value for info in shopping.info)
    assert downloads(shopping.get("download_button")) == [
        "Add to note: the intake note with the agreed changes"
    ]
    demo.button(key="approve").click().run()
    assert not demo.exception
    assert "Download the list (CSV)" in downloads(demo.tabs[4].get("download_button"))


def headline(app: AppTest) -> str:
    """The run's headline: the alert that names the trace, whatever the status."""
    alerts = (*app.success, *app.warning, *app.error)
    return next(str(alert.value) for alert in alerts if "· trace" in alert.value)


def downloads(elements: Sequence[object]) -> list[str]:
    """The labels of download buttons, as AppTest exposes them."""
    return [str(getattr(element, "label", "")) for element in elements]


def test_an_ambiguous_note_asks_instead_of_planning(demo: AppTest) -> None:
    generate(demo, "dev-008")

    assert demo.warning[0].icon == "❓"
    assert demo.warning[0].value.startswith("**Needs clarification**")
    assert any("tree nuts or peanut" in md.value for md in demo.markdown)


def test_scenario_3_asks_which_restriction_to_relax(demo: AppTest) -> None:
    generate(demo, "scenario:conflict")

    assert demo.warning[0].value.startswith("**Needs clarification**")
    assert any("the exclusion of legume" in md.value for md in demo.markdown)


def test_scenario_4_turns_on_faults_and_shows_the_recovery(demo: AppTest) -> None:
    assert demo.toggle(key="faults").value is False
    elapsed = generate(demo, "scenario:faults")

    assert demo.toggle(key="faults").value is True
    assert elapsed < BUDGET_S
    assert demo.success[0].value.startswith("**Plan ready**")
    trace = demo.tabs[-1]
    assert "Faults and retries" in [header.value for header in trace.subheader]
    recoveries = trace.dataframe[-1].value
    assert set(recoveries["Event"]) == {"injected fault", "retry"}
    assert set(recoveries["Error code"]) == {"EXTERNAL_RATE_LIMITED", "EXTERNAL_MALFORMED_RESPONSE"}
    assert recoveries["Call recovered"].all()


def test_without_faults_the_trace_shows_no_recovery(demo: AppTest) -> None:
    generate(demo, "dev-001")
    trace = demo.tabs[-1]
    assert "Faults and retries" not in [header.value for header in trace.subheader]


def test_scenario_5_revises_through_the_suggested_requests(demo: AppTest) -> None:
    generate(demo, "scenario:revision")
    chips = [button for button in demo.button if (button.key or "").startswith("chip-")]
    assert len(chips) == 6
    for index in range(len(chips)):
        demo.button(key=f"chip-{index}").click().run()
        assert not demo.exception
    review = demo.tabs[0]
    assert any("remove the peanut allergy" in w.value.lower() for w in review.warning)
    assert len(review.chat_message) == 12
    assert re.search(r"answered in \d+\.\d s", headline(demo))
    versions = demo.tabs[7]
    assert any("Version 4" in expander.label for expander in versions.expander)
    demo.button(key="decline-p1").click().run()
    assert not demo.exception
    assert re.search(r"updated in \d+\.\d s", headline(demo))
    assert not any("remove the peanut allergy" in w.value.lower() for w in demo.tabs[0].warning)


def test_a_meals_alternatives_can_be_shown_and_used(demo: AppTest) -> None:
    generate(demo, "dev-001")
    first = next(b for b in demo.button if (b.key or "").startswith("alt-"))
    first.click().run()
    assert not demo.exception
    uses = [b for b in demo.button if (b.key or "").startswith("use-")]
    assert 0 < len(uses) <= 3
    uses[0].click().run()
    assert not demo.exception
    assert re.search(r"updated in \d+\.\d s", headline(demo))
    assert "version 2" in headline(demo)
    assert not any((b.key or "").startswith("use-") for b in demo.button)


def test_a_demo_plan_is_explained_offline_with_citations(demo: AppTest) -> None:
    generate(demo, "dev-001")
    explanation = demo.tabs[6]
    assert any("cites its facts" in caption.value for caption in explanation.caption)
    demo.button(key="explain-1").click().run()
    assert not demo.exception
    explanation = demo.tabs[6]
    sentences = [
        md
        for md in explanation.markdown
        if re.search(r":gray-badge\[[a-z ]+ [A-Z]\d+\]$", md.value)
    ]
    assert sentences
    # Hovering a sentence shows the facts it cites, by id.
    assert all(re.match(r"\*\*[A-Z]\d+\*\* ", md.help or "") for md in sentences)
    assert explanation.expander[0].label.startswith("The ")
    # Facts are listed with their ids, so every citation can be checked by the reader.
    facts = [md.value for md in explanation.expander[0].markdown]
    assert any(fact.startswith(":gray-badge[safety check S1]") for fact in facts)


def test_a_question_is_answered_in_a_chat_below_the_note(demo: AppTest) -> None:
    generate(demo, "dev-008")
    note = demo.text_area(key="note").value
    assert demo.get("chat_message")
    assert any("needs live mode" in caption.value for caption in demo.caption)
    next(area for area in demo.text_area if area.label == "Your answer").set_value(
        "Tree nuts only."
    )
    next(button for button in demo.button if button.label == "Answer").click().run()
    assert not demo.exception
    # The answer joins the conversation; the note itself is unchanged.
    assert any("Tree nuts only" in md.value for md in demo.markdown)
    assert demo.text_area(key="note").value == note


def test_the_llm_only_tab_says_offline_has_no_recording_for_a_note(demo: AppTest) -> None:
    generate(demo, "dev-001")
    baseline = demo.tabs[5]
    assert demo.tabs[5].label == "LLM only"
    assert any("one prompt" in caption.value for caption in baseline.caption)
    next(button for button in baseline.button if button.label == "Ask the LLM alone").click().run()
    assert not demo.exception
    assert any("no recorded LLM-only answer" in info.value for info in demo.tabs[5].info)
