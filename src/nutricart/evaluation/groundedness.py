# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Claim-level groundedness of plan explanations: the labelling sheet and its score.

The post-check (ADR-041) proves that every kept sentence cites real facts and invents no
number. It cannot tell whether a claim built from true numbers is itself true, so a person
labels each kept sentence: how many claims it makes, and how many its cited facts support.
Groundedness is supported claims over all claims. The sheet lists each cited fact's text
beside the sentence, so a label needs nothing but the row.

Since ADR-050 the labellers are judge models from families other than the explainer's, one
file each (``groundedness_<judge>.csv``), checked against each other and, on a sample, by
the author (``groundedness_check.csv``).
"""

import csv
import io
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from pydantic import ValidationError

from nutricart.domain.errors import ConfigError, validation_messages
from nutricart.domain.models import Explanation, GroundednessLabel

# The plan's sample (§5.8); not a tunable.
PLANS: Final = 30
SHEET_COLUMNS: Final = (
    "note_id",
    "sentence",
    "text",
    "cites",
    "cited_facts",
    "claims",
    "supported",
    "comment",
)
SHEET_FILE: Final = "groundedness.csv"
CHECK_FILE: Final = "groundedness_check.csv"
CHECK_COLUMNS: Final = (
    "note_id",
    "sentence",
    "text",
    "cites",
    "cited_facts",
    "judge_claims",
    "judge_supported",
    "judge_comment",
    "agree",
    "your_note",
)
_JUDGE_PREFIX: Final = "groundedness_"
_LABELS: Final = ("note_id", "sentence", "claims", "supported")
# The columns a judge copies from the sheet and must leave unchanged.
_FIXED: Final = SHEET_COLUMNS[:5]
_INVALID: Final = "The groundedness labels are invalid. Each entry in errors names a row."
_INVALID_CHECK: Final = "The author's check is invalid. Each entry in errors names a row."


def render_sheet(explanations: Sequence[tuple[str, Explanation]]) -> str:
    """One CSV row per kept sentence, with its cited facts, and empty label columns."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(SHEET_COLUMNS)
    for note_id, explanation in explanations:
        facts = {item.id: item.text for item in explanation.context}
        for number, sentence in enumerate(explanation.sentences, start=1):
            writer.writerow(
                (
                    note_id,
                    number,
                    sentence.text,
                    " ".join(sentence.cites),
                    "\n".join(f"{cite}: {facts[cite]}" for cite in sentence.cites),
                    "",
                    "",
                    "",
                )
            )
    return buffer.getvalue()


def drop_counts(explanations: Iterable[Explanation]) -> dict[str, int]:
    """How many sentences the post-check dropped, by reason."""
    counts = Counter(dropped.reason for item in explanations for dropped in item.dropped)
    return dict(sorted(counts.items()))


def judge_files(directory: Path) -> dict[str, Path]:
    """Each judge's labelled file in ``directory``, by judge name (``groundedness_<judge>.csv``)."""
    return {
        path.stem.removeprefix(_JUDGE_PREFIX): path
        for path in sorted(directory.glob(f"{_JUDGE_PREFIX}*.csv"))
        if path.name != CHECK_FILE
    }


def read_labels(path: Path, sheet: Path | None = None) -> tuple[GroundednessLabel, ...]:
    """Read a filled sheet's labels; rows still unlabelled are an error.

    With ``sheet``, the file must hold the sheet's rows in its order, with the sentence and
    its cited facts unchanged, so a judge cannot have dropped, reordered or rewritten one.

    Raises:
        ConfigError: The file is missing, a row is unlabelled or invalid, or it differs from
            the sheet. Errors name the spreadsheet row, never the sentence.
    """
    rows = _rows(path, _INVALID)
    errors: dict[str, list[str]] = {}
    if sheet is not None:
        errors.update(_differences(path.name, rows, _rows(sheet, _INVALID)))
    labels: list[GroundednessLabel] = []
    # Numbered as a spreadsheet shows them: the header is row 1. A cited fact can span lines,
    # so the file's line number would not match.
    for number, row in enumerate(rows, start=2):
        line = f"{path.name} row {number}: "
        try:
            labels.append(GroundednessLabel.model_validate({key: row.get(key) for key in _LABELS}))
        except ValidationError as exc:
            errors.update(validation_messages(exc, prefix=line, whole="row"))
    if errors:
        raise ConfigError(_INVALID, errors=errors)
    return tuple(labels)


def _rows(path: Path, message: str) -> list[dict[str, str]]:
    if not path.is_file():
        raise ConfigError(message, errors={path.name: ["The file does not exist."]})
    # utf-8-sig: a spreadsheet saving as UTF-8 may add a byte-order mark.
    return list(csv.DictReader(io.StringIO(path.read_text(encoding="utf-8-sig"))))


def _differences(
    name: str, rows: Sequence[Mapping[str, str]], sheet: Sequence[Mapping[str, str]]
) -> dict[str, list[str]]:
    if len(rows) != len(sheet):
        return {name: [f"It has {len(rows)} rows; the sheet has {len(sheet)}."]}
    return {
        f"{name} row {number}": ["It differs from the sheet outside the label columns."]
        for number, (row, original) in enumerate(zip(rows, sheet, strict=True), start=2)
        if any(row.get(key) != original[key] for key in _FIXED)
    }


@dataclass(frozen=True, slots=True)
class Agreement:
    """How two judges' labels of the same sentences compare.

    The verdict is whether a sentence is fully supported. ``kappa`` is Cohen's kappa on that
    verdict, ``None`` when chance alone would explain every agreement.
    """

    sentences: int
    same_verdict: int
    same_unsupported: int
    same_claims: int
    kappa: float | None


def agreement(first: Sequence[GroundednessLabel], second: Sequence[GroundednessLabel]) -> Agreement:
    """Compare two judges' labels, which must cover the same sentences in the same order."""
    pairs = list(zip(first, second, strict=True))
    count = len(pairs)
    verdicts = [(_full(a), _full(b)) for a, b in pairs]
    same = sum(a == b for a, b in verdicts)
    kappa: float | None = None
    if count:
        first_full = sum(a for a, _ in verdicts) / count
        second_full = sum(b for _, b in verdicts) / count
        chance = first_full * second_full + (1 - first_full) * (1 - second_full)
        kappa = (same / count - chance) / (1 - chance) if chance < 1 else None
    return Agreement(
        sentences=count,
        same_verdict=same,
        same_unsupported=sum(a.claims - a.supported == b.claims - b.supported for a, b in pairs),
        same_claims=sum(a.claims == b.claims for a, b in pairs),
        kappa=kappa,
    )


def _full(label: GroundednessLabel) -> bool:
    return label.supported == label.claims


@dataclass(frozen=True, slots=True)
class AuthorCheck:
    """The author's check of one judge on a sample: rows answered, and those agreed with."""

    judge: str
    rows: int
    checked: int
    agreed: int


def read_check(path: Path, judges: Mapping[str, Sequence[GroundednessLabel]]) -> AuthorCheck:
    """Read the author's check, and find the judge whose labels it shows.

    ``agree`` is ``yes`` or ``no``; a blank row is not checked yet and is left out.

    Raises:
        ConfigError: An answer is not yes or no, or no judge's labels match the sheet's.
    """
    rows = _rows(path, _INVALID_CHECK)
    errors: dict[str, list[str]] = {}
    answers: list[str] = []
    for number, row in enumerate(rows, start=2):
        answer = (row.get("agree") or "").strip().lower()
        if answer not in {"yes", "no", ""}:
            errors[f"{path.name} row {number}"] = ["Write yes or no in agree."]
        answers.append(answer)
    shown = [
        (
            row.get("note_id"),
            row.get("sentence"),
            row.get("judge_claims"),
            row.get("judge_supported"),
        )
        for row in rows
    ]
    judge = next(
        (
            name
            for name, labels in judges.items()
            if set(shown)
            <= {
                (label.note_id, str(label.sentence), str(label.claims), str(label.supported))
                for label in labels
            }
        ),
        None,
    )
    if judge is None:
        errors[path.name] = ["Its judge columns match no judge's labels."]
    if errors or judge is None:
        raise ConfigError(_INVALID_CHECK, errors=errors)
    return AuthorCheck(
        judge=judge,
        rows=len(rows),
        checked=sum(1 for answer in answers if answer),
        agreed=answers.count("yes"),
    )


def groundedness(labels: Iterable[GroundednessLabel]) -> float | None:
    """Supported claims over all claims; ``None`` when nothing is labelled."""
    rows = list(labels)
    claims = sum(row.claims for row in rows)
    return sum(row.supported for row in rows) / claims if claims else None


def by_note(labels: Iterable[GroundednessLabel]) -> Mapping[str, float]:
    """Each note's own groundedness, to show how evenly it is spread."""
    claims: Counter[str] = Counter()
    supported: Counter[str] = Counter()
    for row in labels:
        claims[row.note_id] += row.claims
        supported[row.note_id] += row.supported
    return {note_id: supported[note_id] / claims[note_id] for note_id in sorted(claims)}
