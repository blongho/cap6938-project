# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Scores a linker against the gold FoodData Central links: accuracy at 1 and at 5.

A linker scores at rank k for an ingredient when one of its first k candidates is among the
gold link's acceptable foods. An ingredient with no candidate counts as a miss. The searches
are replayed from the committed fixtures, so the naive and hybrid linkers are compared on
exactly the same hits.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Literal

from nutricart.config import NutritionSettings
from nutricart.domain.models import GoldLink
from nutricart.kg.loader import KnowledgeGraph, NodeKind
from nutricart.nutrition.hybrid import Similarity
from nutricart.nutrition.table import build_linker
from nutricart.ports.nutrients import NutrientSource

LinkerName = Literal["naive", "hybrid", "cascade"]


@dataclass(frozen=True, slots=True)
class LinkAccuracy:
    """One linker's accuracy on a set of gold links, and the ingredients it missed at 1."""

    linker: LinkerName
    links: int
    at_1: float
    at_5: float
    unlinked: int
    missed: tuple[str, ...]


def names(kg: KnowledgeGraph, kg_id: str) -> tuple[str, ...]:
    """What the table build searches for an ingredient: its label, then its aliases."""
    return (kg.label(NodeKind.INGREDIENT, kg_id), *kg.aliases.get(kg_id, ()))


def link_accuracy(
    linker_name: LinkerName,
    gold: Iterable[GoldLink],
    kg: KnowledgeGraph,
    source: NutrientSource,
    settings: NutritionSettings,
    similarity: Similarity,
    *,
    canned: Mapping[str, bool] | None = None,
) -> LinkAccuracy:
    """Run one linker over the gold links and score its rankings.

    ``canned`` says which ingredients the recipes measure in cans, as the table build does.
    """
    linker = build_linker(source, settings.model_copy(update={"linker": linker_name}), similarity)
    links = list(gold)
    at_1 = at_5 = unlinked = 0
    missed: list[str] = []
    for link in links:
        ranked = [
            item.candidate.fdc_id
            for item in linker.candidates(
                names(kg, link.kg_id), canned=(canned or {}).get(link.kg_id, False)
            )
        ]
        unlinked += not ranked
        first = bool(ranked) and ranked[0] in link.acceptable
        at_1 += first
        at_5 += any(fdc_id in link.acceptable for fdc_id in ranked[:5])
        if not first:
            missed.append(link.kg_id)
    total = len(links) or 1
    return LinkAccuracy(
        linker=linker_name,
        links=len(links),
        at_1=at_1 / total,
        at_5=at_5 / total,
        unlinked=unlinked,
        missed=tuple(missed),
    )
