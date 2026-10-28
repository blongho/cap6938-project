# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""nDCG@10 and Recall@20 follow their textbook definitions on hand-checked rankings."""

import math
from collections.abc import Sequence

import pytest

from nutricart.benchmark import load_gold_profiles
from nutricart.domain.models import ClientProfile, MealType, RankedRecipe, RelevanceJudgments
from nutricart.evaluation.ranking import ndcg_at, recall_at, score_ranking
from tests.conftest import PROJECT_ROOT

GRADES = {"a": 3, "b": 2, "c": 1, "d": 0}


def test_the_ideal_order_scores_one() -> None:
    assert ndcg_at(["a", "b", "c"], GRADES) == pytest.approx(1.0)


def test_ndcg_uses_exponential_gain_and_log_discount() -> None:
    ideal = 7 + 3 / math.log2(3) + 1 / math.log2(4)
    swapped = 3 + 7 / math.log2(3) + 1 / math.log2(4)
    assert ndcg_at(["b", "a", "c"], GRADES) == pytest.approx(swapped / ideal)


def test_a_relevant_recipe_never_ranked_still_costs() -> None:
    # The ideal includes "a" although the ranking never returned it.
    assert ndcg_at(["b"], GRADES) == pytest.approx(3 / (7 + 3 / math.log2(3) + 1 / math.log2(4)))


def test_only_the_first_k_count() -> None:
    assert ndcg_at(["d", "a"], GRADES, k=1) == 0.0
    assert recall_at(["c", "a", "b"], GRADES, k=2) == pytest.approx(0.5)


def test_recall_counts_grades_two_and_three() -> None:
    assert recall_at(["a", "c", "d"], GRADES) == pytest.approx(0.5)
    assert recall_at(["a", "b"], GRADES) == pytest.approx(1.0)


def test_a_note_with_nothing_relevant_has_no_score() -> None:
    weak = {"c": 1, "e": 1, "d": 0}
    assert recall_at(["c", "e"], weak) is None
    assert ndcg_at([], {"d": 0}) is None


class FixedRanking:
    def __init__(self, order: Sequence[str]) -> None:
        self._order = order

    def ranking(self, profile: ClientProfile, slot: MealType) -> Sequence[RankedRecipe]:
        return [
            RankedRecipe(
                recipe_id=recipe_id,
                score=1.0,
                dense=1.0,
                cross_encoder=0.0,
                nutrient_fit=0.0,
                preference=0.0,
            )
            for recipe_id in self._order
        ]


def test_means_skip_notes_with_nothing_relevant_and_say_how_many_were_scored() -> None:
    profile = load_gold_profiles(PROJECT_ROOT / "data")["dev-011"].profile
    assert profile is not None
    judged = [
        RelevanceJudgments(note_id="dev-001", slot="dinner", grades={"a": 3, "b": 2}),
        RelevanceJudgments(note_id="dev-002", slot="dinner", grades={"a": 1, "b": 1}),
    ]
    score = score_ranking(
        "dense", FixedRanking(["b", "a"]), judged, {"dev-001": profile, "dev-002": profile}
    )
    assert (score.judged, score.scored) == (2, 1)
    assert score.recall == pytest.approx(1.0)
    assert score.ndcg == pytest.approx((3 + 7 / math.log2(3)) / (7 + 3 / math.log2(3)))
    assert score.notes[1].ndcg is None
