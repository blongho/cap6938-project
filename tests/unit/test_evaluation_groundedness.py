# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The groundedness sheet carries what a labeller needs, and labels score claim by claim."""

import csv
import io
from pathlib import Path

import pytest

from nutricart.domain.errors import ConfigError
from nutricart.domain.models import (
    ContextItem,
    DroppedSentence,
    Explanation,
    ExplanationSentence,
    GroundednessLabel,
)
from nutricart.evaluation.groundedness import (
    SHEET_COLUMNS,
    by_note,
    drop_counts,
    groundedness,
    read_labels,
    render_sheet,
)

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


def labelled(tmp_path: Path, *rows: tuple[str, str, str]) -> Path:
    sheet = render_sheet([("dev-001", EXPLANATION)])
    filled = list(csv.DictReader(io.StringIO(sheet)))
    for row, (claims, supported, note) in zip(filled, rows, strict=True):
        row.update(claims=claims, supported=supported, comment=note)
    path = tmp_path / "groundedness.csv"
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=SHEET_COLUMNS)
        writer.writeheader()
        writer.writerows(filled)
    return path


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
