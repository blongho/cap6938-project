# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Scores the planner's ranking of a slot against graded relevance: nDCG@10 and Recall@20.

The ranking is the planner's own (:meth:`Planner.ranking`): the safe candidates of the
slot's retrieval, in dense order or reranked for the profile. The gold profile is the input,
so parsing errors do not count.

- **nDCG@10** uses the gain 2^grade - 1 and the ideal order of every judged recipe of the
  slot, so a relevant recipe the retriever never returned still costs.
- **Recall@20** is the share of recipes graded 2 or 3 found in the first 20.

Both are averaged over the notes with at least one recipe graded 2 or 3. On a note whose
safe recipes are all graded 1, every order scores the same, so the note says nothing about
ranking; the count of scored notes is reported beside each mean.
"""

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Literal, Protocol

from nutricart.domain.models import ClientProfile, MealType, RankedRecipe, RelevanceJudgments

RankerName = Literal["dense", "reranked"]

# The metrics as the project plan defines them (§6); they are not tunables.
NDCG_K: Final = 10
RECALL_K: Final = 20
RELEVANT: Final = 2


class Ranking(Protocol):
    """What is scored: :meth:`nutricart.planner.propose.Planner.ranking`."""

    def ranking(self, profile: ClientProfile, slot: MealType) -> Sequence[RankedRecipe]:
        """The slot's safe candidates, best first."""
        ...


@dataclass(frozen=True, slots=True)
class NoteRanking:
    """One note's scores, or ``None`` when it has no recipe graded 2 or 3."""

    note_id: str
    ranked: int
    relevant: int
    ndcg: float | None
    recall: float | None


@dataclass(frozen=True, slots=True)
class RankingScore:
    """One ranker's means over the scored notes, and every note's own scores."""

    ranker: RankerName
    judged: int
    scored: int
    ndcg: float | None
    recall: float | None
    notes: tuple[NoteRanking, ...]


def ndcg_at(ranked: Sequence[str], grades: Mapping[str, int], k: int = NDCG_K) -> float | None:
    """Normalized DCG at ``k`` with gain 2^grade - 1; ``None`` when nothing has a gain."""
    ideal = _dcg(sorted(grades.values(), reverse=True)[:k])
    if ideal == 0:
        return None
    return _dcg([grades.get(recipe_id, 0) for recipe_id in ranked[:k]]) / ideal


def recall_at(ranked: Sequence[str], grades: Mapping[str, int], k: int = RECALL_K) -> float | None:
    """Share of recipes graded at least 2 in the first ``k``; ``None`` when there are none."""
    relevant = {recipe_id for recipe_id, grade in grades.items() if grade >= RELEVANT}
    if not relevant:
        return None
    return len(relevant.intersection(ranked[:k])) / len(relevant)


def score_ranking(
    ranker: RankerName,
    planner: Ranking,
    judgments: Iterable[RelevanceJudgments],
    profiles: Mapping[str, ClientProfile],
) -> RankingScore:
    """Rank each judged note's slot with ``planner`` and score it against the grades."""
    notes: list[NoteRanking] = []
    for row in judgments:
        ranked = [item.recipe_id for item in planner.ranking(profiles[row.note_id], row.slot)]
        relevant = sum(grade >= RELEVANT for grade in row.grades.values())
        notes.append(
            NoteRanking(
                note_id=row.note_id,
                ranked=len(ranked),
                relevant=relevant,
                ndcg=ndcg_at(ranked, row.grades) if relevant else None,
                recall=recall_at(ranked, row.grades),
            )
        )
    return RankingScore(
        ranker=ranker,
        judged=len(notes),
        scored=sum(note.recall is not None for note in notes),
        ndcg=_mean(note.ndcg for note in notes),
        recall=_mean(note.recall for note in notes),
        notes=tuple(notes),
    )


def _dcg(grades: Iterable[int]) -> float:
    return sum((2.0**grade - 1) / math.log2(rank + 2) for rank, grade in enumerate(grades))


def _mean(values: Iterable[float | None]) -> float | None:
    present = [value for value in values if value is not None]
    return sum(present) / len(present) if present else None
