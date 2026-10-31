# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The relevance review samples drafted fit grades by grade, and reads the author's answers."""

import csv
import io
import json
from decimal import Decimal
from pathlib import Path

import pytest

from nutricart.config import Settings, load_settings
from nutricart.domain.errors import ConfigError
from nutricart.domain.models import IngredientLine, Recipe, RelevanceJudgments
from nutricart.evaluation.relevance_review import (
    PER_GRADE,
    REVIEW_COLUMNS,
    REVIEW_FILE,
    read_review,
    render,
    sample,
)
from nutricart.evaluation.runner import run_relevance_review, run_relevance_review_score


def recipe(recipe_id: str) -> Recipe:
    return Recipe(
        id=recipe_id,
        title=recipe_id.replace("-", " ").title(),
        meal_types=frozenset({"dinner"}),
        servings=4,
        ingredients=(
            IngredientLine(raw="200 g rice", name="rice", quantity=Decimal(200), unit="g"),
        ),
        tags=frozenset({"mexican"}),
        source="test",
        license="CC-BY-4.0",
    )


RECIPES = {f"r{number:02d}": recipe(f"r{number:02d}") for number in range(40)}
JUDGMENTS = (
    RelevanceJudgments(
        note_id="dev-011",
        slot="dinner",
        grades={recipe_id: number % 4 for number, recipe_id in enumerate(RECIPES)},
    ),
)


def test_the_sample_takes_each_fit_grade_in_its_share_and_never_grade_zero() -> None:
    items = sample("project", JUDGMENTS, RECIPES, {"dev-011": ["mexican"]}, seed=7)
    counts = {grade: sum(item.grade == grade for item in items) for grade in (0, 1, 2, 3)}
    assert counts == {0: 0, **PER_GRADE}
    assert items == sample("project", JUDGMENTS, RECIPES, {"dev-011": ["mexican"]}, seed=7)
    assert items != sample("project", JUDGMENTS, RECIPES, {"dev-011": ["mexican"]}, seed=8)


def test_a_grade_with_too_few_rows_gives_all_it_has() -> None:
    few = (RelevanceJudgments(note_id="dev-011", slot="dinner", grades={"r00": 3, "r01": 1}),)
    items = sample("project", few, RECIPES, {}, seed=7)
    assert sorted(item.grade for item in items) == [1, 3]


def test_the_sheet_shows_what_the_grade_was_judged_from() -> None:
    items = sample("project", JUDGMENTS, RECIPES, {"dev-011": ["mexican"]}, seed=7)
    rows = list(csv.DictReader(io.StringIO(render(items))))
    assert tuple(rows[0]) == REVIEW_COLUMNS
    assert rows[0]["preferences"] == "mexican"
    assert rows[0]["ingredients"] == "200 g rice"
    assert all(row["agree"] == row["your_grade"] == "" for row in rows)


def write(path: Path, answers: list[tuple[str, str]]) -> None:
    items = sample("project", JUDGMENTS, RECIPES, {}, seed=7)[: len(answers)]
    rows = list(csv.DictReader(io.StringIO(render(items))))
    for row, (agree, grade) in zip(rows, answers, strict=True):
        row.update(agree=agree, your_grade=grade)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=REVIEW_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)


def test_the_review_counts_answers_and_lists_each_correction(tmp_path: Path) -> None:
    path = tmp_path / REVIEW_FILE
    write(path, [("yes", ""), (" No ", "0"), ("", "")])
    review = read_review(path)
    assert (review.rows, review.checked, review.agreed) == (3, 2, 1)
    [(library, note_id, _, drafted, reviewed)] = review.corrections
    assert (library, note_id, reviewed) == ("project", "dev-011", 0)
    assert drafted in {1, 2, 3}


def test_a_bad_answer_or_a_no_without_a_grade_is_refused(tmp_path: Path) -> None:
    path = tmp_path / REVIEW_FILE
    write(path, [("maybe", ""), ("no", ""), ("no", "4")])
    with pytest.raises(ConfigError) as caught:
        read_review(path)
    assert set(caught.value.errors) == {f"{REVIEW_FILE} row {row}" for row in (2, 3, 4)}


def review_settings(tmp_path: Path) -> Settings:
    settings = load_settings(mode="offline")
    benchmark = tmp_path / "benchmark"
    benchmark.mkdir()
    for name in ("relevance.jsonl", "relevance_archive.jsonl"):
        (benchmark / name).write_text("", encoding="utf-8")
    paths = settings.paths.model_copy(update={"data_dir": tmp_path, "runs_dir": tmp_path / "runs"})
    return settings.model_copy(update={"paths": paths})


def test_the_sheet_is_never_overwritten(tmp_path: Path) -> None:
    settings = review_settings(tmp_path)
    (tmp_path / "benchmark" / REVIEW_FILE).write_text("answers", encoding="utf-8")
    with pytest.raises(ConfigError, match="exists already"):
        run_relevance_review(settings)
    assert (tmp_path / "benchmark" / REVIEW_FILE).read_text(encoding="utf-8") == "answers"


def test_a_scored_review_has_a_manifest(tmp_path: Path) -> None:
    settings = review_settings(tmp_path)
    write(tmp_path / "benchmark" / REVIEW_FILE, [("yes", ""), ("no", "2")])
    payload = json.loads(run_relevance_review_score(settings).read_text(encoding="utf-8"))
    assert (payload["checked"], payload["agreed"]) == (2, 1)
    assert payload["corrections"][0]["reviewed"] == 2
    assert payload["seed"] == settings.seed
    assert "relevance_review.csv" in payload["file_sha256"]
