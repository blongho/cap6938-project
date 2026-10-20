# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Greedy weekly selection with maximal marginal relevance (MMR).

Each meal slot is filled day by day from its safe candidates. A candidate's value is
``lambda * relevance - (1 - lambda) * similarity``, where similarity is to the recipes
already chosen for that slot, so the week stays varied while preferring relevant recipes.
The rules:

* no recipe appears twice in the week;
* a lunch or dinner does not repeat the previous day's main protein in that slot, unless
  no other safe candidate is left;
* when a slot runs out of unused safe candidates, planning stops with ``InfeasiblePlan``
  rather than repeating a recipe or relaxing safety.

A revised week keeps its fixed meals where they are and leaves skipped meals out. A meal the
dietitian described ("something with chicken") is chosen among the candidates that match the
description, when any does.

Ties are broken by recipe id, so the same inputs always give the same week.
"""

from collections.abc import Callable, Collection, Mapping, Sequence
from decimal import Decimal
from typing import Final, get_args

from nutricart.domain.errors import InfeasiblePlan
from nutricart.domain.models import IngredientNutrition, MealType, PlannedMeal, Recipe, ScoredRecipe
from nutricart.nutrition.verifier import line_grams

PROTEIN_SLOTS: Final = frozenset({"lunch", "dinner"})
# A recipe with less protein than this per serving has no main protein.
_MIN_PROTEIN_G: Final = Decimal(5)
_HUNDRED: Final = Decimal(100)
_TOO_FEW: Final = (
    "Too few safe recipes are left to plan this week. Relax a constraint or plan fewer meals."
)


def main_protein(recipe: Recipe, table: Mapping[str, IngredientNutrition]) -> str | None:
    """The ingredient that gives a serving the most protein, or ``None`` below 5 g."""
    best: tuple[Decimal, str] | None = None
    for line in recipe.ingredients:
        row = table.get(line.kg_id or "")
        if row is None:
            continue
        protein = line_grams(line, table) * row.per_100g.protein_g / _HUNDRED / recipe.servings
        if best is None or (protein, line.kg_id or "") > best:
            best = (protein, line.kg_id or "")
    return best[1] if best is not None and best[0] >= _MIN_PROTEIN_G else None


def select_week(
    candidates: Mapping[MealType, Sequence[ScoredRecipe]],
    meal_slots: Mapping[MealType, int],
    *,
    similarity: Callable[[str, str], float],
    proteins: Mapping[str, str | None],
    mmr_lambda: float,
    fixed: Mapping[tuple[int, MealType], str] | None = None,
    skipped: Collection[tuple[int, MealType]] = frozenset(),
    wishes: Mapping[tuple[int, MealType], Collection[str]] | None = None,
) -> tuple[PlannedMeal, ...]:
    """Choose one recipe per planned day of each slot, at scale 1.

    Args:
        candidates: Safe candidates per slot, with relevance scores.
        meal_slots: Days per week to plan each slot; day 1 onward.
        similarity: Cosine similarity of two recipes.
        proteins: Main protein of each candidate recipe.
        mmr_lambda: Weight of relevance against variety.
        fixed: Meals that keep their recipe, by day and slot.
        skipped: Meals left out of the week.
        wishes: For a meal to fill, the candidates that match what the dietitian asked for.

    Raises:
        InfeasiblePlan: A slot has fewer unused safe candidates than days to fill.
    """
    fixed = fixed or {}
    wishes = wishes or {}
    used: set[str] = set(fixed.values())
    meals: list[PlannedMeal] = []
    for slot in get_args(MealType):
        chosen: list[str] = []
        for day in range(1, meal_slots.get(slot, 0) + 1):
            if (day, slot) in skipped:
                continue
            if (kept := fixed.get((day, slot))) is not None:
                chosen.append(kept)
                meals.append(PlannedMeal(day=day, slot=slot, recipe_id=kept, scale=Decimal(1)))
                continue
            pool = [item for item in candidates.get(slot, ()) if item.recipe_id not in used]
            wanted = wishes.get((day, slot), ())
            pool = [item for item in pool if item.recipe_id in wanted] or pool
            if not pool:
                raise InfeasiblePlan(
                    _TOO_FEW,
                    errors={
                        slot: [
                            f"Only {len(set(chosen))} safe {slot} recipes for "
                            f"{meal_slots[slot]} days."
                        ]
                    },
                )
            previous = proteins.get(chosen[-1]) if chosen and slot in PROTEIN_SLOTS else None
            varied = [
                item
                for item in pool
                if previous is None or proteins.get(item.recipe_id) != previous
            ]

            def value(item: ScoredRecipe, chosen: list[str] = chosen) -> tuple[float, str]:
                overlap = max((similarity(item.recipe_id, other) for other in chosen), default=0.0)
                mmr = mmr_lambda * item.score - (1 - mmr_lambda) * overlap
                return (-mmr, item.recipe_id)

            best = min(varied or pool, key=value)
            used.add(best.recipe_id)
            chosen.append(best.recipe_id)
            meals.append(
                PlannedMeal(day=day, slot=slot, recipe_id=best.recipe_id, scale=Decimal(1))
            )
    return tuple(meals)
