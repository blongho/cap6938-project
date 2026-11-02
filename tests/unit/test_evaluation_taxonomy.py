# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The failure taxonomy: which results count, how they are drawn, what the rules settle,
and how the judges' labels are read and compared."""

import csv
import io
import json
from pathlib import Path

import pytest

from nutricart.config import Settings, load_settings
from nutricart.domain.errors import ConfigError, ErrorCode
from nutricart.domain.models import ConversationResult, FieldCounts, NoteResult, Violation
from nutricart.evaluation.runner import run_taxonomy_score
from nutricart.evaluation.taxonomy import (
    CATEGORIES,
    FAILURES,
    SHEET_COLUMNS,
    SHEET_FILE,
    Failure,
    agreement,
    counts,
    examples,
    failures,
    profile_errors,
    read_labels,
    render_sheet,
    rule,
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
        [
            Failure("run-1", note(trace_id="a" * 32, outcome="infeasible", details=("No.",))),
            Failure("run-1", conversation()),
        ],
        {"dev-001": "Vegan, 1800 kcal."},
    )
    rows = list(csv.DictReader(io.StringIO(sheet)))
    assert tuple(rows[0]) == SHEET_COLUMNS
    assert [(row["kind"], row["case_id"], row["attempt"]) for row in rows] == [
        ("note", "dev-001", "1"),
        ("conversation", "cv-004", ""),
    ]
    assert [(row["note"], row["details"], row["rule"]) for row in rows] == [
        ("Vegan, 1800 kcal.", "No.", ""),
        ("Vegan, 1800 kcal.", "", "agent"),
    ]
    assert all(row["category"] == row["comment"] == "" for row in rows)


def counted(correct: int, predicted: int, gold: int) -> FieldCounts:
    return FieldCounts(correct=correct, predicted=predicted, gold=gold)


def test_a_misread_field_is_a_profile_error_but_a_missing_side_is_not() -> None:
    misread = note(profile={"allergens": counted(1, 2, 1), "diet": counted(1, 1, 1)})
    assert profile_errors(misread) == ("allergens: 1 of 1 right, 2 read",)
    assert profile_errors(note(profile={"diet": counted(0, 1, 0)})) == ()
    assert profile_errors(note(profile={"diet": counted(0, 0, 1)})) == ()


@pytest.mark.parametrize(
    ("result", "category"),
    [
        (note(outcome="error", error_code=ErrorCode.CACHE_MISS), "provider"),
        (note(outcome="asked", profile={"allergens": counted(1, 2, 1)}), "parse"),
        (note(outcome="error", error_code=ErrorCode.PARSE_FAILED), "parse"),
        (note(outcome="asked"), "clarification"),
        (note(expected="ask", outcome="infeasible"), "clarification"),
        (note(safe=False, within_tolerance=False), "safety"),
        (
            note(safe=True, verifiable=True, slots_complete=True, within_tolerance=False),
            "nutrition",
        ),
        (note(safe=True, within_tolerance=True, list_complete=False), "shopping"),
        (note(outcome="infeasible", error_code=ErrorCode.INFEASIBLE_PLAN), None),
        (note(safe=True, verifiable=False, within_tolerance=False), None),
        (note(outcome="error", error_code=ErrorCode.INTERNAL_ERROR), None),
        (conversation(), "agent"),
        (conversation(error_code=ErrorCode.EXTERNAL_TIMEOUT), "provider"),
        (conversation(error_code=ErrorCode.INFEASIBLE_PLAN), None),
    ],
)
def test_the_rules_settle_only_what_the_record_shows(
    result: NoteResult | ConversationResult, category: str | None
) -> None:
    assert rule(result) == category


SHEET = (
    Failure("run-1", note("dev-001", outcome="infeasible", error_code=ErrorCode.INFEASIBLE_PLAN)),
    Failure("run-1", note("dev-002", outcome="asked")),
    Failure("run-1", note("dev-003", outcome="infeasible", error_code=ErrorCode.INFEASIBLE_PLAN)),
)


def write_sheet(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / SHEET_FILE
    path.write_text(render_sheet(SHEET, {}), encoding="utf-8")
    return path


def write_judge(directory: Path, name: str, categories: list[str], **changes: str) -> Path:
    rows = list(csv.DictReader(io.StringIO((directory / SHEET_FILE).read_text("utf-8"))))
    for row, category in zip(rows, categories, strict=True):
        row.update(category=category, **changes)
    path = directory / f"taxonomy_{name}.csv"
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=SHEET_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    return path


def test_a_judge_labels_the_open_rows_and_the_rules_keep_theirs(tmp_path: Path) -> None:
    sheet = write_sheet(tmp_path)
    labels = read_labels(write_judge(tmp_path, "a", ["Library ", "", "nutrition"]), sheet)
    assert labels.categories == ("library", "clarification", "nutrition")
    assert labels.judged == ("library", None, "nutrition")
    assert counts(labels)["clarification"] == 1
    assert list(counts(labels)) == list(CATEGORIES)
    assert examples(labels) == {
        "clarification": "dev-002",
        "nutrition": "dev-003",
        "library": "dev-001",
    }


def test_a_missing_unknown_or_overruling_label_is_refused(tmp_path: Path) -> None:
    sheet = write_sheet(tmp_path)
    with pytest.raises(ConfigError) as caught:
        read_labels(write_judge(tmp_path, "a", ["", "parse", "hunger"]), sheet)
    assert set(caught.value.errors) == {f"taxonomy_a.csv row {row}" for row in (2, 3, 4)}
    with pytest.raises(ConfigError) as caught:
        read_labels(write_judge(tmp_path, "b", ["library", "", "library"], note="x"), sheet)
    assert "differs from the sheet" in caught.value.errors["taxonomy_b.csv row 2"][0]


def test_agreement_counts_only_the_judged_rows(tmp_path: Path) -> None:
    sheet = write_sheet(tmp_path)
    first = read_labels(write_judge(tmp_path, "a", ["library", "", "nutrition"]), sheet)
    second = read_labels(write_judge(tmp_path, "b", ["library", "", "retrieval"]), sheet)
    found = agreement(first, second)
    assert (found.rows, found.same) == (2, 1)
    assert found.kappa == pytest.approx(1 / 3)
    assert agreement(first, first).kappa == 1.0


def score_settings(tmp_path: Path) -> Settings:
    settings = load_settings(mode="offline")
    paths = settings.paths.model_copy(update={"runs_dir": tmp_path / "runs"})
    return settings.model_copy(update={"paths": paths})


def test_the_score_uses_the_newest_sheet_and_has_a_manifest(tmp_path: Path) -> None:
    settings = score_settings(tmp_path)
    with pytest.raises(ConfigError, match="No A1 taxonomy sheet"):
        run_taxonomy_score(settings, "dev", "A1")
    write_sheet(tmp_path / "runs" / "taxonomy-A1-dev-20261101T000000Z")
    newest = tmp_path / "runs" / "taxonomy-A1-dev-20261102T000000Z"
    write_sheet(newest)
    with pytest.raises(ConfigError, match="No judge"):
        run_taxonomy_score(settings, "dev", "A1")
    write_judge(newest, "claude", ["library", "", "nutrition"])
    write_judge(newest, "gemini", ["library", "", "library"])
    payload = json.loads(run_taxonomy_score(settings, "dev", "A1").read_text("utf-8"))
    assert payload["sheet"] == newest.name
    assert [judge["judge"] for judge in payload["judges"]] == ["claude", "gemini"]
    assert (payload["judges"][0]["by_rules"], payload["judges"][0]["by_judge"]) == (1, 2)
    assert payload["judges"][1]["counts"]["library"] == 2
    assert payload["agreement"][0]["same"] == 1
    assert len(payload["file_sha256"]) == 3
