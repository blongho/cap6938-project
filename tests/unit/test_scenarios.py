# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The demo scenarios load in order, with their notes, and refuse what they cannot name."""

import shutil
from pathlib import Path

import pytest

from nutricart.domain.errors import ConfigError
from nutricart.scenarios import SCENARIOS_FILE, load_scenarios
from tests.conftest import PROJECT_ROOT

DATA = PROJECT_ROOT / "data"


def test_the_scenarios_follow_the_presentation_order_with_their_notes() -> None:
    scenarios = load_scenarios(DATA)
    assert [item.id for item in scenarios] == [
        "typical",
        "hidden-allergen",
        "conflict",
        "faults",
        "revision",
    ]
    assert all(item.note for item in scenarios)
    assert [item.id for item in scenarios if item.faults] == ["faults"]
    revision = scenarios[-1]
    assert (revision.note_id, revision.conversation) == ("dev-038", "cv-001")


@pytest.mark.parametrize(
    ("entry", "problem"),
    [
        ("  - {id: x, title: X, summary: S, note_id: dev-999}\n", "note that does not exist"),
        (
            "  - {id: x, title: X, summary: S, note_id: dev-001, conversation: cv-001}\n",
            "not about the scenario's note",
        ),
        ("  - {id: x, title: X, summary: S}\n", "file"),
    ],
)
def test_a_scenario_naming_nothing_real_is_refused(
    tmp_path: Path, entry: str, problem: str
) -> None:
    shutil.copytree(DATA / "benchmark", tmp_path / "benchmark")
    (tmp_path / SCENARIOS_FILE).parent.mkdir(parents=True)
    (tmp_path / SCENARIOS_FILE).write_text("scenarios:\n" + entry, encoding="utf-8")
    with pytest.raises(ConfigError) as caught:
        load_scenarios(tmp_path)
    assert problem in str(caught.value.errors)
