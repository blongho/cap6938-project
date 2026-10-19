# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""From a client profile to a proposed week.

The steps run in order: constraints, retrieval, safety filter, selection, portions and
verification. The language model takes no part here. Recipes are chosen by retrieval and
selection, and only recipes the knowledge-graph checker passes can be chosen. The chosen week
is checked again at the end, and that re-check, not the filter, is what a result's safety
rests on.
"""

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager, nullcontext
from typing import Final

import numpy as np

from nutricart.config import Settings
from nutricart.domain.errors import ConstraintConflict
from nutricart.domain.models import (
    ClientProfile,
    IngredientNutrition,
    MealPlan,
    MealProposal,
    MealType,
    Recipe,
    RetrievalQuery,
    ScoredRecipe,
    Violation,
)
from nutricart.domain.vocabulary import DIET_LABELS
from nutricart.nutrition.verifier import check_plan, recipe_per_serving
from nutricart.planner.portions import portion
from nutricart.planner.selector import main_protein, select_week
from nutricart.ports.checker import Checker
from nutricart.ports.retrieval import Retriever
from nutricart.retrieval.index import RecipeIndex, query_text

StepScope = Callable[[str], AbstractContextManager[object]]
_ASK_FIRST: Final = "The note leaves questions open. Answer them before a plan is made."


def _no_scope(_: str) -> AbstractContextManager[object]:
    return nullcontext()


class Planner:
    """Proposes a week for a profile."""

    def __init__(
        self,
        *,
        checker: Checker,
        retriever: Retriever,
        index: RecipeIndex,
        recipes: Mapping[str, Recipe],
        table: Mapping[str, IngredientNutrition],
        settings: Settings,
        step: StepScope = _no_scope,
    ) -> None:
        """Create the planner.

        Args:
            checker: The knowledge-graph safety checker.
            retriever: Candidate recipes per meal-slot query.
            index: The recipe index, for recipe similarity.
            recipes: Every recipe, by id.
            table: The nutrient table.
            settings: Planning, nutrition and embedding settings.
            step: Opens a scope around each step, such as a trace span.
        """
        self._checker = checker
        self._retriever = retriever
        self._recipes = recipes
        self._settings = settings
        self._step = step
        self._per_serving = {
            key: recipe_per_serving(value, table) for key, value in recipes.items()
        }
        self._proteins = {key: main_protein(value, table) for key, value in recipes.items()}
        rows = index.rows
        vectors = index.vectors

        def similarity(first: str, second: str) -> float:
            return float(np.dot(vectors[rows[first]], vectors[rows[second]]))

        self._similarity = similarity

    def propose(self, profile: ClientProfile) -> MealProposal:
        """Propose a week.

        Raises:
            ConstraintConflict: The profile carries open questions; ``errors`` lists them.
            InfeasiblePlan: Too few safe recipes are left for a slot.
        """
        if profile.ambiguities:
            raise ConstraintConflict(_ASK_FIRST, errors={"ambiguities": list(profile.ambiguities)})
        with self._step("constraints"):
            forbidden = self._checker.compile_constraints(profile)
        slots = [slot for slot, days in profile.meal_slots.items() if days > 0]
        with self._step("retrieve"):
            hits = {slot: self._retriever.retrieve(self._query(profile, slot)) for slot in slots}
        rejected: list[Violation] = []
        candidates: dict[MealType, list[ScoredRecipe]] = {}
        with self._step("filter"):
            for slot in slots:
                candidates[slot] = []
                for hit in hits[slot]:
                    violations = self._checker.check(self._recipes[hit.recipe_id], forbidden)
                    if violations:
                        rejected.extend(v for v in violations if v not in rejected)
                    else:
                        candidates[slot].append(hit)
        with self._step("select"):
            meals = select_week(
                candidates,
                profile.meal_slots,
                similarity=self._similarity,
                proteins=self._proteins,
                mmr_lambda=self._settings.planning.mmr_lambda,
            )
        with self._step("portions"):
            meals = portion(
                meals, profile, self._per_serving, self._settings.planning, self._settings.nutrition
            )
        with self._step("verify"):
            check = check_plan(meals, profile, self._per_serving, self._settings.nutrition)
            violations = tuple(
                violation
                for recipe_id in dict.fromkeys(meal.recipe_id for meal in meals)
                for violation in self._checker.check(self._recipes[recipe_id], forbidden)
            )
        return MealProposal(
            profile=profile,
            plan=MealPlan(
                slots=meals,
                totals=check.average_day,
                days=check.days,
                deviations=check.deviations,
            ),
            rejected=tuple(rejected),
            violations=violations,
        )

    def _query(self, profile: ClientProfile, slot: MealType) -> RetrievalQuery:
        text = query_text(self._settings.embeddings, DIET_LABELS[profile.diet], slot)
        return RetrievalQuery(slot=slot, text=text, k=self._settings.planning.retrieval_k)
