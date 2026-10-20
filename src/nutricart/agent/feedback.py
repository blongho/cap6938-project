# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Learning from rejections: the pattern question.

Each rejected recipe already pushes its meal's query away from it (Rocchio feedback, in
:mod:`nutricart.retrieval.dense`). This module looks across rejections. When a configured
number of rejected recipes have main proteins under one knowledge-graph node, such as three
fish dishes under fish, the agent should ask whether to exclude that food. It asks rather than
acts, because the pattern is an inference, not something the dietitian said.

The most specific shared node wins, so three salmon dishes suggest salmon, not fish. A node
the profile already forbids, or one already asked about, is never suggested again.
"""

from collections.abc import Callable, Collection, Sequence

import networkx as nx

from nutricart.domain.models import PatternQuestion
from nutricart.kg.loader import KnowledgeGraph, NodeKind, normalize_name


def rejection_pattern(
    rejected: Sequence[str],
    *,
    proteins: Callable[[str], str | None],
    kg: KnowledgeGraph,
    threshold: int,
    forbidden: Collection[str],
    asked: Collection[str],
) -> PatternQuestion | None:
    """The question the rejections raise, or ``None`` when they share nothing enough.

    Args:
        rejected: Rejected recipe ids, oldest first.
        proteins: The main protein of a recipe, or ``None`` when it has none.
        kg: The knowledge graph.
        threshold: Rejections that must share a node.
        forbidden: Ingredient ids the profile already forbids.
        asked: Foods already suggested in this session, as the question names them.
    """
    sharing: dict[str, list[str]] = {}
    for recipe_id in rejected:
        if (protein := proteins(recipe_id)) is None:
            continue
        for node in {protein, *nx.descendants(kg.composition, protein)}:
            sharing.setdefault(node, []).append(recipe_id)
    candidates = [
        (len(nx.ancestors(kg.composition, node)), node, recipes)
        for node, recipes in sharing.items()
        if len(recipes) >= threshold and node not in forbidden and _food(kg, node) not in asked
    ]
    if not candidates:
        return None
    _, node, recipes = min(candidates)
    food = _food(kg, node)
    return PatternQuestion(
        food=food,
        question=f"The client has turned down {len(recipes)} dishes with {food}. Exclude {food}?",
        recipes=tuple(recipes),
    )


def _food(kg: KnowledgeGraph, node: str) -> str:
    return normalize_name(kg.label(NodeKind.INGREDIENT, node))
