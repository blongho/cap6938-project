# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Claim-level groundedness of plan explanations: the labelling sheet and its score.

The post-check (ADR-041) proves that every kept sentence cites real facts and invents no
number. It cannot tell whether a claim built from true numbers is itself true, so a person
labels each kept sentence: how many claims it makes, and how many its cited facts support.
Groundedness is supported claims over all claims. The sheet lists each cited fact's text
beside the sentence, so a label needs nothing but the row.
"""

import csv
import io
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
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
_LABELS: Final = ("note_id", "sentence", "claims", "supported")
_INVALID: Final = "The groundedness labels are invalid. Each entry in errors names a row."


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


def read_labels(path: Path) -> tuple[GroundednessLabel, ...]:
    """Read a filled sheet's labels; rows still unlabelled are an error.

    Raises:
        ConfigError: The file is missing, or a row is unlabelled or invalid. Errors name the
            spreadsheet row, never the sentence.
    """
    if not path.is_file():
        raise ConfigError(_INVALID, errors={path.name: ["The file does not exist."]})
    labels: list[GroundednessLabel] = []
    errors: dict[str, list[str]] = {}
    reader = csv.DictReader(io.StringIO(path.read_text(encoding="utf-8")))
    # Numbered as a spreadsheet shows them: the header is row 1. A cited fact can span lines,
    # so the file's line number would not match.
    for number, row in enumerate(reader, start=2):
        line = f"{path.name} row {number}: "
        try:
            labels.append(GroundednessLabel.model_validate({key: row.get(key) for key in _LABELS}))
        except ValidationError as exc:
            errors.update(validation_messages(exc, prefix=line, whole="row"))
    if errors:
        raise ConfigError(_INVALID, errors=errors)
    return tuple(labels)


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
