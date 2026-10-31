# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The groundedness sheet carries what a labeller needs, and labels score claim by claim."""

import csv
import io
import json
from pathlib import Path

import pytest

from nutricart.config import Settings, load_settings
from nutricart.domain.errors import ConfigError
from nutricart.domain.models import (
    ContextItem,
    DroppedSentence,
    Explanation,
    ExplanationSentence,
    GroundednessLabel,
)
from nutricart.evaluation.groundedness import (
    CHECK_COLUMNS,
    CHECK_FILE,
    SHEET_COLUMNS,
    SHEET_FILE,
    agreement,
    by_note,
    drop_counts,
    groundedness,
    judge_files,
    read_check,
    read_labels,
    render_sheet,
)
from nutricart.evaluation.runner import run_groundedness_score

EXPLANATION = Explanation(
    sentences=(
        ExplanationSentence(text="Energy is 2% under the 1800 kcal target.", cites=("N1",)),
        ExplanationSentence(text="Every meal passed the safety re-check.", cites=("S1", "M1")),
    ),
    context=(
        ContextItem(id="N1", kind="nutrition", text="Energy 1764 kcal, 2% under 1800, inside."),
        ContextItem(id="S1", kind="safety", text="Safety re-check: no violations."),
        ContextItem(id="M1", kind="meal", text="Lentil soup, Monday lunch."),
    ),
    dropped=(
        DroppedSentence(text="It is ideal.", reason="no_citation"),
        DroppedSentence(text="It has 40 g fibre.", reason="unsupported_number"),
        DroppedSentence(text="It is cheap.", reason="no_citation"),
    ),
)


def test_the_sheet_has_one_row_per_kept_sentence_with_its_cited_facts() -> None:
    rows = list(csv.DictReader(io.StringIO(render_sheet([("dev-001", EXPLANATION)]))))
    assert tuple(rows[0]) == SHEET_COLUMNS
    assert [(row["note_id"], row["sentence"]) for row in rows] == [
        ("dev-001", "1"),
        ("dev-001", "2"),
    ]
    assert rows[1]["cites"] == "S1 M1"
    assert rows[1]["cited_facts"] == (
        "S1: Safety re-check: no violations.\nM1: Lentil soup, Monday lunch."
    )
    assert all(row["claims"] == row["supported"] == row["comment"] == "" for row in rows)


def test_dropped_sentences_are_counted_by_reason() -> None:
    assert drop_counts([EXPLANATION, EXPLANATION]) == {"no_citation": 4, "unsupported_number": 2}


def labelled(tmp_path: Path, *rows: tuple[str, str, str], name: str = "groundedness.csv") -> Path:
    sheet = render_sheet([("dev-001", EXPLANATION)])
    filled = list(csv.DictReader(io.StringIO(sheet)))
    for row, (claims, supported, note) in zip(filled, rows, strict=True):
        row.update(claims=claims, supported=supported, comment=note)
    path = tmp_path / name
    write(path, SHEET_COLUMNS, filled)
    return path


def write(path: Path, columns: tuple[str, ...], rows: list[dict[str, str]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def blank_sheet(directory: Path) -> Path:
    path = directory / SHEET_FILE
    path.write_text(render_sheet([("dev-001", EXPLANATION)]), encoding="utf-8")
    return path


def label(sentence: int, claims: int, supported: int) -> GroundednessLabel:
    return GroundednessLabel(
        note_id="dev-001", sentence=sentence, claims=claims, supported=supported
    )


def test_a_filled_sheet_scores_supported_claims_over_all_claims(tmp_path: Path) -> None:
    path = labelled(tmp_path, ("2", "2", ""), ("2", "1", "overreaches"))
    labels = read_labels(path)
    assert labels == (
        GroundednessLabel(note_id="dev-001", sentence=1, claims=2, supported=2),
        GroundednessLabel(note_id="dev-001", sentence=2, claims=2, supported=1),
    )
    assert groundedness(labels) == pytest.approx(0.75)
    assert by_note(labels) == {"dev-001": pytest.approx(0.75)}


def test_an_unlabelled_or_impossible_row_names_its_spreadsheet_row(tmp_path: Path) -> None:
    path = labelled(tmp_path, ("", "", ""), ("1", "2", ""))
    with pytest.raises(ConfigError) as caught:
        read_labels(path)
    assert any("groundedness.csv row 2" in key for key in caught.value.errors)
    assert any("groundedness.csv row 3" in key for key in caught.value.errors)
    assert "Energy" not in str(caught.value.errors)


def test_nothing_labelled_has_no_score() -> None:
    assert groundedness([]) is None


def test_judge_files_are_named_after_their_judge_and_leave_out_the_check(
    tmp_path: Path,
) -> None:
    for name in (SHEET_FILE, CHECK_FILE, "groundedness_gemini.csv", "groundedness_claude.csv"):
        (tmp_path / name).write_text("", encoding="utf-8")
    assert judge_files(tmp_path) == {
        "claude": tmp_path / "groundedness_claude.csv",
        "gemini": tmp_path / "groundedness_gemini.csv",
    }


def test_a_judge_file_must_keep_the_sheets_rows_unchanged(tmp_path: Path) -> None:
    sheet = blank_sheet(tmp_path)
    path = labelled(tmp_path, ("2", "2", ""), ("1", "1", ""), name="groundedness_judge.csv")
    assert len(read_labels(path, sheet)) == 2
    rows = list(csv.DictReader(io.StringIO(path.read_text(encoding="utf-8"))))
    rows[1]["text"] = "Every meal is perfect."
    write(path, SHEET_COLUMNS, rows)
    with pytest.raises(ConfigError) as caught:
        read_labels(path, sheet)
    assert list(caught.value.errors) == ["groundedness_judge.csv row 3"]
    write(path, SHEET_COLUMNS, rows[:1])
    with pytest.raises(ConfigError) as caught:
        read_labels(path, sheet)
    assert caught.value.errors["groundedness_judge.csv"] == ["It has 1 rows; the sheet has 2."]


def test_a_byte_order_mark_from_a_spreadsheet_is_ignored(tmp_path: Path) -> None:
    path = labelled(tmp_path, ("2", "2", ""), ("2", "1", ""))
    path.write_text("\ufeff" + path.read_text(encoding="utf-8"), encoding="utf-8")
    assert groundedness(read_labels(path)) == pytest.approx(0.75)


def test_agreement_compares_verdicts_and_corrects_for_chance() -> None:
    first = [label(1, 2, 2), label(2, 3, 1), label(3, 2, 2), label(4, 1, 0)]
    second = [label(1, 3, 3), label(2, 3, 2), label(3, 2, 1), label(4, 1, 0)]
    found = agreement(first, second)
    assert (found.sentences, found.same_verdict, found.same_unsupported, found.same_claims) == (
        4,
        3,
        2,
        3,
    )
    # Observed 3/4; each judge calls a quarter or a half fully supported by chance.
    assert found.kappa == pytest.approx(0.5)


def test_agreement_on_one_verdict_alone_has_no_kappa() -> None:
    labels = [label(1, 2, 2), label(2, 1, 1)]
    assert agreement(labels, labels).kappa is None


def check_rows(answers: tuple[str, ...], supported: str = "2") -> list[dict[str, str]]:
    return [
        {
            "note_id": "dev-001",
            "sentence": str(number),
            "judge_claims": "2",
            "judge_supported": supported,
            "agree": answer,
        }
        for number, answer in enumerate(answers, start=1)
    ]


def test_the_authors_check_names_its_judge_and_counts_answered_rows(tmp_path: Path) -> None:
    judges = {
        "claude": [label(1, 2, 1), label(2, 2, 1)],
        "gemini": [label(1, 2, 2), label(2, 2, 2)],
    }
    path = tmp_path / CHECK_FILE
    write(path, CHECK_COLUMNS, check_rows(("yes", " No ")))
    found = read_check(path, judges)
    assert (found.judge, found.rows, found.checked, found.agreed) == ("gemini", 2, 2, 1)
    write(path, CHECK_COLUMNS, check_rows(("yes", "")))
    assert read_check(path, judges).checked == 1


def test_a_check_with_a_bad_answer_or_no_matching_judge_is_refused(tmp_path: Path) -> None:
    judges = {"gemini": [label(1, 2, 2), label(2, 2, 2)]}
    path = tmp_path / CHECK_FILE
    write(path, CHECK_COLUMNS, check_rows(("yes", "maybe")))
    with pytest.raises(ConfigError) as caught:
        read_check(path, judges)
    assert list(caught.value.errors) == [f"{CHECK_FILE} row 3"]
    write(path, CHECK_COLUMNS, check_rows(("yes", "yes"), supported="1"))
    with pytest.raises(ConfigError) as caught:
        read_check(path, judges)
    assert list(caught.value.errors) == [CHECK_FILE]


def scoring_settings(tmp_path: Path) -> Settings:
    settings = load_settings(mode="offline")
    paths = settings.paths.model_copy(update={"data_dir": tmp_path, "runs_dir": tmp_path / "runs"})
    return settings.model_copy(update={"paths": paths})


def test_the_score_reports_each_judge_and_their_agreement(tmp_path: Path) -> None:
    benchmark = tmp_path / "benchmark"
    benchmark.mkdir()
    blank_sheet(benchmark)
    labelled(benchmark, ("2", "2", ""), ("2", "1", "x"), name="groundedness_claude.csv")
    labelled(benchmark, ("2", "2", ""), ("1", "1", ""), name="groundedness_gemini.csv")
    path = run_groundedness_score(scoring_settings(tmp_path))
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert [(row["judge"], row["groundedness"]) for row in payload["judges"]] == [
        ("claude", 0.75),
        ("gemini", 1.0),
    ]
    assert payload["agreement"][0]["same_verdict"] == 1
    assert payload["author_check"] is None
    # Outside the project, a file is named without its directory.
    assert set(payload["file_sha256"]) == {
        "groundedness.csv",
        "groundedness_claude.csv",
        "groundedness_gemini.csv",
    }


def test_scoring_without_a_judge_is_refused(tmp_path: Path) -> None:
    (tmp_path / "benchmark").mkdir()
    blank_sheet(tmp_path / "benchmark")
    with pytest.raises(ConfigError, match="No judge"):
        run_groundedness_score(scoring_settings(tmp_path))
