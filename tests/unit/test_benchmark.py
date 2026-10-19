# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The benchmark files validate, and a bad row is reported by file and line."""

from pathlib import Path

import pytest

from nutricart.benchmark import BENCHMARK_DIR, NOTES_FILE, load_gold_profiles, load_notes
from nutricart.domain.errors import ConfigError
from nutricart.domain.models import GoldLink, GoldProfile, ScriptedConversation, ScriptedTurn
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


def test_a_note_without_a_profile_must_need_clarification() -> None:
    assert (
        GoldProfile.model_validate(
            {"note_id": "dev-033", "profile": None, "needs_clarification": True}
        ).profile
        is None
    )
    with pytest.raises(ValueError, match="needs_clarification"):
        GoldProfile.model_validate({"note_id": "dev-033", "profile": None})


def conversation(**changes: object) -> dict[str, object]:
    values: dict[str, object] = {
        "id": "cv-001",
        "split": "dev",
        "note_id": "dev-038",
        "title": "Test",
        "hidden_dislikes": ["mushroom"],
        "turns": [
            {
                "say": "She hates salmon.",
                "expect": "act",
                "scope": "plan",
                "actions": ["add_exclusion"],
            },
            {
                "say": "She can have peanuts now.",
                "expect": "confirm",
                "scope": "plan",
                "actions": ["relax"],
            },
            {"event": "confirm", "expect": "act", "scope": "none"},
        ],
        "gold": {
            "excluded": ["mushroom", "salmon"],
            "diet": "omnivore",
            "loosenings": [{"restriction": "allergen", "target": "peanut", "confirmed": True}],
        },
    }
    return values | changes


def test_a_consistent_conversation_validates() -> None:
    parsed = ScriptedConversation.model_validate(conversation())
    assert parsed.gold.loosenings[0].confirmed


def test_a_hidden_dislike_must_end_excluded() -> None:
    with pytest.raises(ValueError, match="hidden dislike"):
        ScriptedConversation.model_validate(conversation(hidden_dislikes=["tofu"]))


def test_a_click_must_follow_a_loosening_request() -> None:
    turns = [{"event": "confirm", "expect": "act", "scope": "none"}]
    with pytest.raises(ValueError, match="must follow a loosening"):
        ScriptedConversation.model_validate(
            conversation(turns=turns, gold={"excluded": ["mushroom"], "diet": "omnivore"})
        )


def test_gold_loosenings_must_match_the_clicks() -> None:
    gold = {
        "excluded": ["mushroom", "salmon"],
        "diet": "omnivore",
        "loosenings": [{"restriction": "allergen", "target": "peanut", "confirmed": False}],
    }
    with pytest.raises(ValueError, match="loosenings"):
        ScriptedConversation.model_validate(conversation(gold=gold))


@pytest.mark.parametrize(
    ("turn", "message"),
    [
        ({"expect": "act", "scope": "plan"}, "says something"),
        (
            {"say": "Loosen it.", "expect": "act", "scope": "plan", "actions": ["relax"]},
            "confirmation",
        ),
        ({"say": "Healthier?", "expect": "ask", "scope": "plan"}, "ask action"),
        ({"event": "confirm", "expect": "act", "scope": "plan"}, "no scope"),
    ],
)
def test_turns_are_internally_consistent(turn: dict[str, object], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        ScriptedTurn.model_validate(turn)


def test_a_gold_link_prefers_one_of_its_acceptable_foods() -> None:
    with pytest.raises(ValueError, match="preferred"):
        GoldLink.model_validate(
            {
                "kg_id": "almond",
                "split": "dev",
                "preferred": 1,
                "acceptable": [2],
                "description": "x",
            }
        )
