# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The failure taxonomy's sample: which results count, how they are drawn, what a row says."""

import csv
import io

from nutricart.domain.errors import ErrorCode
from nutricart.domain.models import ConversationResult, NoteResult, Violation
from nutricart.evaluation.taxonomy import (
    FAILURES,
    SHEET_COLUMNS,
    Failure,
    failures,
    render_sheet,
    sample,
    symptoms,
)


def note(note_id: str = "dev-001", **fields: object) -> NoteResult:
    values: dict[str, object] = {
        "note_id": note_id,
        "attempt": 1,
        "expected": "plan",
        "outcome": "planned",
        "success": False,
        "latency_ms": 1.0,
    }
    return NoteResult.model_validate(values | fields)


def conversation(**fields: object) -> ConversationResult:
    values: dict[str, object] = {
        "conversation_id": "cv-004",
        "note_id": "dev-001",
        "recorded": True,
    }
    return ConversationResult.model_validate(values | fields)


def test_only_supported_failures_and_played_failed_conversations_count() -> None:
    found = failures(
        "run",
        [note(), note("dev-002", success=True), note("dev-003", supported=False)],
        [conversation(), conversation(recorded=False), conversation(success=True)],
    )
    assert [failure.result for failure in found] == [note(), conversation()]


def test_the_sample_is_seeded_bounded_and_in_pool_order() -> None:
    pool = [Failure("run", note(f"dev-{number:03d}")) for number in range(1, 61)]
    drawn = sample(pool, seed=7)
    assert len(drawn) == FAILURES
    assert drawn == sample(pool, seed=7)
    assert drawn != sample(pool, seed=8)
    positions = [pool.index(failure) for failure in drawn]
    assert positions == sorted(positions)
    assert sample(pool[:5], seed=7) == pool[:5]


def test_symptoms_name_what_the_scorer_saw() -> None:
    violation = Violation(
        recipe_id="r1", ingredient="butter", rule="allergen", kg_path=("Butter", "Milk")
    )
    assert symptoms(note(violations=(violation,), within_tolerance=False)) == (
        "allergen: butter in r1; nutrition outside tolerance"
    )
    assert symptoms(note(expected="ask")) == "planned, but the note needs a question"
    assert symptoms(note(outcome="error", error_code=ErrorCode.CACHE_MISS)) == (
        "error, but the note can be planned"
    )
    assert symptoms(conversation(checks={"excluded": False, "diet": True})) == (
        "failed check: excluded"
    )


def test_the_sheet_leaves_the_labels_empty() -> None:
    sheet = render_sheet(
        [Failure("run-1", note(trace_id="a" * 32)), Failure("run-1", conversation())]
    )
    rows = list(csv.DictReader(io.StringIO(sheet)))
    assert tuple(rows[0]) == SHEET_COLUMNS
    assert [(row["kind"], row["case_id"], row["attempt"]) for row in rows] == [
        ("note", "dev-001", "1"),
        ("conversation", "cv-004", ""),
    ]
    assert all(row["category"] == row["comment"] == "" for row in rows)
