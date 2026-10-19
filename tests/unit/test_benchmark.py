# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The benchmark files validate, and a bad row is reported by file and line."""

from pathlib import Path

import pytest

from nutricart.benchmark import BENCHMARK_DIR, NOTES_FILE, load_gold_profiles, load_notes
from nutricart.domain.errors import ConfigError
from nutricart.domain.models import GoldProfile
from tests.conftest import PROJECT_ROOT

DATA = PROJECT_ROOT / "data"


def test_note_ids_are_unique_and_every_note_has_gold() -> None:
    notes = load_notes(DATA)
    ids = [note.id for note in notes]
    assert len(ids) == len(set(ids))
    assert set(ids) == set(load_gold_profiles(DATA))


def test_a_split_filters_the_notes() -> None:
    assert {note.split for note in load_notes(DATA, "dev")} == {"dev"}


def test_a_bad_row_is_reported_by_line_without_its_content(tmp_path: Path) -> None:
    folder = tmp_path / BENCHMARK_DIR
    folder.mkdir()
    (folder / NOTES_FILE).write_text(
        '{"id": "dev-001", "split": "dev", "note": "fine"}\n\n'
        '{"id": "Bad Id", "split": "dev", "note": "secret-looking text"}\n',
        encoding="utf-8",
    )
    with pytest.raises(ConfigError) as caught:
        load_notes(tmp_path)
    assert list(caught.value.errors) == ["notes.jsonl:3: id"]
    assert "secret-looking" not in str(caught.value.errors)


def test_a_missing_file_is_reported(tmp_path: Path) -> None:
    with pytest.raises(ConfigError) as caught:
        load_notes(tmp_path)
    assert NOTES_FILE in caught.value.errors


def test_gold_profiles_carry_no_parser_wording() -> None:
    profile = {
        "servings": 1,
        "kcal_per_day": 2000,
        "diet": "omnivore",
        "meal_slots": {"dinner": 7},
        "ambiguities": ["parser text"],
    }
    with pytest.raises(ValueError, match="needs_clarification"):
        GoldProfile.model_validate({"note_id": "dev-001", "profile": profile})
