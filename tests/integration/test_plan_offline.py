# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Build step 5 acceptance: scenario 1 produces a week offline, from committed data only.

Scenario 1 is dev-001, a family of four at 1,800 kcal a day with spinach excluded. Nothing
here touches the network or runs a model: the note's reply, the recipe vectors and the query
vectors are all committed.
"""

import json
from pathlib import Path
from typing import Any

import pytest

from nutricart.benchmark import load_notes
from nutricart.config import Settings, load_settings
from nutricart.domain import errors
from nutricart.planner import __main__ as cli
from nutricart.service import NutriCartService
from tests.conftest import PROJECT_ROOT

NOTES = {note.id: note for note in load_notes(PROJECT_ROOT / "data", "dev")}
SCENARIO_1 = NOTES["dev-001"].note


@pytest.fixture
def offline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setenv("NUTRICART_PATHS__TRACES_DIR", str(tmp_path / "traces"))
    return load_settings(root=PROJECT_ROOT, mode="offline", use_env_file=False)


def spans(settings: Settings) -> list[dict[str, Any]]:
    [trace_file] = settings.resolve(settings.paths.traces_dir).glob("*.jsonl")
    return [json.loads(line) for line in trace_file.read_text(encoding="utf-8").splitlines()]


def test_scenario_1_produces_a_safe_week(offline: Settings) -> None:
    service = NutriCartService(offline)
    proposal = service.propose(SCENARIO_1)
    service.close()

    assert proposal.profile.servings == 4
    assert len(proposal.plan.slots) == 21
    assert len({meal.recipe_id for meal in proposal.plan.slots}) == 21
    assert not proposal.violations
    assert {violation.rule for violation in proposal.rejected} == {"exclusion"}
    assert all("spinach" in violation.kg_path[0].lower() for violation in proposal.rejected)

    recorded = spans(offline)
    names = [span["step"] for span in recorded]
    for step in ("parse", "constraints", "retrieve", "filter", "select", "portions", "verify"):
        assert f"step.{step}" in names
    assert len({span["run_id"] for span in recorded}) == 1
    assert SCENARIO_1 not in json.dumps(recorded)


@pytest.mark.parametrize(
    "note_id", sorted(note.id for note in NOTES.values() if "ambiguous" in note.tags)
)
def test_a_note_with_open_questions_is_not_planned(offline: Settings, note_id: str) -> None:
    with pytest.raises(errors.ConstraintConflict):
        NutriCartService(offline).propose(NOTES[note_id].note)


def test_the_cli_prints_the_week(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    monkeypatch.chdir(PROJECT_ROOT)
    monkeypatch.setenv("NUTRICART_MODE", "offline")
    monkeypatch.setenv("NUTRICART_PATHS__TRACES_DIR", str(tmp_path / "traces"))
    assert cli.main(["--note-id", "dev-001"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("omnivore, 1800 kcal/day, serves 4")
    assert sum(line.startswith("day ") for line in out) == 21
    assert cli.main(["--note-id", "nope"]) == 2
