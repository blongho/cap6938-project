# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The author's review of the AI-drafted relevance grades, on a seeded sample.

The fit grades (3, 2, 1) were drafted with AI assistance; grade 0 is computed by the
knowledge graph and is not reviewed. The sample is stratified by grade so that close and
adjacent fits, which drive nDCG, are not crowded out by the many poor fits. Each row shows
what the grade was judged from: the note's preferences and the recipe's title, tags and
ingredients. The reviewer marks ``agree`` and, on a ``no``, gives the grade they would.
"""

import csv
import io
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from nutricart.determinism import derive_rng
from nutricart.domain.errors import ConfigError
from nutricart.domain.models import LibraryName, Recipe, RelevanceJudgments

REVIEW_FILE: Final = "relevance_review.csv"
# Per library and grade: 20 rows a library, weighted to the grades nDCG rewards. Not tunable:
# the sample size is what the data card reports.
PER_GRADE: Final[Mapping[int, int]] = {3: 7, 2: 7, 1: 6}
REVIEW_COLUMNS: Final = (
    "library",
    "note_id",
    "slot",
    "preferences",
    "recipe_id",
    "title",
    "tags",
    "ingredients",
    "drafted_grade",
    "agree",
    "your_grade",
    "your_note",
)
_INVALID: Final = "The relevance review is invalid. Each entry in errors names a row."


@dataclass(frozen=True, slots=True)
class ReviewItem:
    """One drafted grade drawn for review, with what it was judged from."""

    library: LibraryName
    note_id: str
    slot: str
    preferences: tuple[str, ...]
    recipe: Recipe
    grade: int


def sample(
    library: LibraryName,
    judgments: Sequence[RelevanceJudgments],
    recipes: Mapping[str, Recipe],
    preferences: Mapping[str, Sequence[str]],
    seed: int,
) -> list[ReviewItem]:
    """The library's review rows: :data:`PER_GRADE` drafted grades of each fit, seeded.

    A grade with fewer rows than asked for gives all it has.
    """
    pool = [
        ReviewItem(
            library=library,
            note_id=row.note_id,
            slot=row.slot,
            preferences=tuple(sorted(preferences.get(row.note_id, ()))),
            recipe=recipes[recipe_id],
            grade=grade,
        )
        for row in judgments
        for recipe_id, grade in sorted(row.grades.items())
        if grade in PER_GRADE
    ]
    rng = derive_rng(seed, f"relevance-review-{library}")
    chosen: list[ReviewItem] = []
    for grade, count in PER_GRADE.items():
        graded = [item for item in pool if item.grade == grade]
        chosen += rng.sample(graded, min(count, len(graded)))
    return sorted(chosen, key=lambda item: (item.note_id, item.recipe.id))


def render(items: Sequence[ReviewItem]) -> str:
    """One CSV row per drawn grade, with empty ``agree``, ``your_grade`` and ``your_note``."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(REVIEW_COLUMNS)
    for item in items:
        writer.writerow(
            (
                item.library,
                item.note_id,
                item.slot,
                ", ".join(item.preferences) or "none",
                item.recipe.id,
                item.recipe.title,
                ", ".join(sorted(item.recipe.tags)) or "none",
                "; ".join(line.raw for line in item.recipe.ingredients),
                item.grade,
                "",
                "",
                "",
            )
        )
    return buffer.getvalue()


@dataclass(frozen=True, slots=True)
class Review:
    """The reviewer's answers: rows answered, agreed with, and each correction."""

    rows: int
    checked: int
    agreed: int
    # (library, note_id, recipe_id, drafted, reviewed) for every "no".
    corrections: tuple[tuple[str, str, str, int, int], ...]


def read_review(path: Path) -> Review:
    """Read a review sheet; a row with ``agree`` blank is not reviewed yet.

    Raises:
        ConfigError: An answer is not yes or no, or a "no" gives no grade from 0 to 3.
    """
    if not path.is_file():
        raise ConfigError(_INVALID, errors={path.name: ["The file does not exist."]})
    rows = list(csv.DictReader(io.StringIO(path.read_text(encoding="utf-8-sig"))))
    errors: dict[str, list[str]] = {}
    checked = agreed = 0
    corrections: list[tuple[str, str, str, int, int]] = []
    for number, row in enumerate(rows, start=2):
        answer = (row.get("agree") or "").strip().lower()
        if not answer:
            continue
        if answer not in {"yes", "no"}:
            errors[f"{path.name} row {number}"] = ["Write yes or no in agree."]
            continue
        checked += 1
        if answer == "yes":
            agreed += 1
            continue
        grade = (row.get("your_grade") or "").strip()
        if grade not in {"0", "1", "2", "3"}:
            errors[f"{path.name} row {number}"] = ["After no, write your grade, 0 to 3."]
            continue
        corrections.append(
            (
                row["library"],
                row["note_id"],
                row["recipe_id"],
                int(row["drafted_grade"]),
                int(grade),
            )
        )
    if errors:
        raise ConfigError(_INVALID, errors=errors)
    return Review(rows=len(rows), checked=checked, agreed=agreed, corrections=tuple(corrections))
