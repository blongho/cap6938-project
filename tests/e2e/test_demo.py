# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The demo runs scenario 1 end to end offline, inside the latency budget, without keys."""

import time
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
    app.selectbox[0].set_value(note_id).run()
    started = time.perf_counter()
    app.button[0].click().run()
    elapsed = time.perf_counter() - started
    assert not app.exception
    return elapsed


def test_scenario_1_plans_lists_and_matches_offline(demo: AppTest) -> None:
    elapsed = generate(demo, "dev-001")

    assert elapsed < BUDGET_S
    assert demo.success[0].icon == "✅"
    assert demo.success[0].value.startswith("**Plan ready**")
    assert [tab.label for tab in demo.tabs] == [
        "Profile",
        "Recipes",
        "Nutrition",
        "Shopping list",
        "Trace",
    ]
    week = demo.dataframe[1].value
    assert len(week) == 21
    shopping = demo.tabs[3]
    assert any("items matched to a store product" in md.value for md in shopping.markdown)
    assert any("invented products" in info.value for info in shopping.info)
    assert shopping.get("download_button")


def test_an_ambiguous_note_asks_instead_of_planning(demo: AppTest) -> None:
    generate(demo, "dev-008")

    assert demo.warning[0].icon == "❓"
    assert demo.warning[0].value.startswith("**Needs clarification**")
    assert any("tree nuts or peanut" in md.value for md in demo.markdown)
