# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""From a client profile to a proposed week, and from a revised week to the next one.

The steps run in order: constraints, feasibility, retrieval, safety filter, reranking,
selection, portions, repair and verification. The language model takes no part here. Recipes
are chosen by retrieval, reranking and selection, and only recipes the knowledge-graph checker
passes can be chosen. The chosen week is checked again at the end, and that re-check, not the
filter, is what a result's safety rests on.

A revision passes :class:`PlanEdits`: meals to keep, lock or skip, recipes rejected, energy
shifts, wishes for a meal and substituted recipes. The planner fills every other meal the
same way it plans a new week, and checks every meal again, kept ones included.
"""

from collections import Counter
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager, nullcontext
from typing import Final, get_args

import numpy as np

from nutricart.config import Settings
from nutricart.domain.errors import ConstraintConflict
from nutricart.domain.models import (
    ClientProfile,
    ForbiddenSet,
    IngredientNutrition,
    MealPlan,
    MealProposal,
    MealType,
    PlanEdits,
    RankedRecipe,
    Recipe,
    RetrievalQuery,
    ScoredRecipe,
    Violation,
)
from nutricart.domain.vocabulary import DIET_LABELS
from nutricart.nutrition.verifier import check_plan, recipe_per_serving
from nutricart.planner.feasibility import FeasibilityCheck
from nutricart.planner.portions import portion
from nutricart.planner.repair import RepairContext, repair
from nutricart.planner.selector import main_protein, select_week
from nutricart.ports.checker import Checker
from nutricart.ports.retrieval import Reranker, Retriever
from nutricart.retrieval.index import PREFERENCE_TAGS, RecipeIndex, preference_text, query_text

StepScope = Callable[[str], AbstractContextManager[object]]
_ASK_FIRST: Final = "The note leaves questions open. Answer them before a plan is made."
_SLOTS: Final[tuple[MealType, ...]] = get_args(MealType)
# Enough to hold every recipe of a slot, for when the first retrieval leaves too few safe ones.
_EVERY_RECIPE: Final = 500
# A substituted recipe's id is its base recipe's id, this separator, and what changed.
VARIANT_SEPARATOR: Final = "_"


def _no_scope(_: str) -> AbstractContextManager[object]:
    return nullcontext()


def base_recipe(recipe_id: str) -> str:
    """The library recipe a variant was made from, or the recipe itself."""
    return recipe_id.split(VARIANT_SEPARATOR, 1)[0]


class Planner:
    """Proposes a week for a profile, and re-plans a revised one."""

    def __init__(
        self,
        *,
        checker: Checker,
        retriever: Retriever,
        reranker: Reranker | None,
        index: RecipeIndex,
        recipes: Mapping[str, Recipe],
        table: Mapping[str, IngredientNutrition],
        settings: Settings,
        members: Callable[[str], frozenset[str]],
        looser_diet: Callable[[str], str],
        step: StepScope = _no_scope,
    ) -> None:
        """Create the planner.

        Args:
            checker: The knowledge-graph safety checker.
            retriever: Candidate recipes per meal-slot query.
            reranker: Reorders safe candidates for the profile; ``None`` keeps dense order.
            index: The recipe index, for recipe similarity.
            recipes: Every recipe, by id.
            table: The nutrient table.
            settings: Planning, nutrition, rerank and embedding settings.
            members: Every ingredient under a knowledge-graph node, for a meal's wish.
            looser_diet: The diet one step looser than a given one, for conflict questions.
            step: Opens a scope around each step, such as a trace span.
        """
        self._checker = checker
        self._retriever = retriever
        self._reranker = reranker if settings.rerank.enabled else None
        self._recipes = recipes
        self._table = table
        self._settings = settings
        self._members = members
        self._step = step
        self._per_serving = {
            key: recipe_per_serving(value, table) for key, value in recipes.items()
        }
        self._proteins = {key: main_protein(value, table) for key, value in recipes.items()}
        self._feasibility = FeasibilityCheck(
            checker, recipes, self._per_serving, settings, looser_diet
        )
        rows = index.rows
        vectors = index.vectors

        def similarity(first: str, second: str) -> float:
            return float(
                np.dot(vectors[rows[base_recipe(first)]], vectors[rows[base_recipe(second)]])
            )

        self._similarity = similarity

    def propose(self, profile: ClientProfile, edits: PlanEdits | None = None) -> MealProposal:
        """Propose a week, or the next version of a revised one.

        Raises:
            ConstraintConflict: The profile carries open questions, or its restrictions leave
                too few safe recipes; ``message`` is the question and ``errors`` says why.
            InfeasiblePlan: Too few safe recipes are left for a slot.
        """
        if profile.ambiguities:
            raise ConstraintConflict(_ASK_FIRST, errors={"ambiguities": list(profile.ambiguities)})
        edits = edits or PlanEdits()
        recipes = {**self._recipes, **{variant.id: variant for variant in edits.variants}}
        per_serving = {
            **self._per_serving,
            **{v.id: recipe_per_serving(v, self._table) for v in edits.variants},
        }
        fixed = {(meal.day, meal.slot): meal.recipe_id for meal in edits.fixed}
        skipped = {(ref.day, ref.slot) for ref in edits.skipped}
        to_fill = [
            (day, slot)
            for slot in _SLOTS
            for day in range(1, profile.meal_slots.get(slot, 0) + 1)
            if (day, slot) not in fixed and (day, slot) not in skipped
        ]
        needed = Counter(slot for _, slot in to_fill)
        with self._step("constraints"):
            forbidden = self._checker.compile_constraints(profile)
        with self._step("feasibility"):
            if to_fill:
                self._feasibility.check(
                    profile,
                    needed,
                    unavailable=edits.rejected | frozenset(base_recipe(i) for i in fixed.values()),
                )
        slots = [slot for slot in _SLOTS if profile.meal_slots.get(slot, 0) > 0]
        rejected: list[Violation] = []
        ranked: dict[MealType, tuple[ScoredRecipe, ...]] = {}
        for slot in slots:
            query = self._query(profile, slot, edits.rejected)
            safe = self._safe_candidates(query, forbidden, rejected, minimum=needed[slot])
            with self._step("rerank"):
                ranked[slot] = (
                    tuple(
                        ScoredRecipe(recipe_id=item.recipe_id, score=item.score)
                        for item in self._reranker.ranked(query, safe, profile)
                    )
                    if self._reranker is not None
                    else safe
                )
        with self._step("select"):
            meals = select_week(
                ranked,
                profile.meal_slots,
                similarity=self._similarity,
                proteins={**self._proteins, **self._variant_proteins(edits)},
                mmr_lambda=self._settings.planning.mmr_lambda,
                fixed=fixed,
                skipped=skipped,
                wishes=self._wishes(edits, ranked, recipes),
            )
        shifts = {(shift.day, shift.slot): shift.factor for shift in edits.shifts}
        planning, nutrition = self._settings.planning, self._settings.nutrition
        # Without the verifier (ablation A4) every meal keeps one serving and nothing is repaired.
        verified = self._settings.eval.verifier
        if verified:
            with self._step("portions"):
                meals = portion(meals, profile, per_serving, planning, nutrition, shifts)
        rounds, repair_needed = 0, False
        if verified and planning.repair_rounds:
            with self._step("repair"):
                proteins = {**self._proteins, **self._variant_proteins(edits)}
                repaired = repair(
                    meals,
                    {slot: [item.recipe_id for item in ranked[slot]] for slot in slots},
                    {(ref.day, ref.slot) for ref in edits.locked},
                    RepairContext(
                        profile=profile,
                        per_serving=per_serving,
                        planning=planning,
                        nutrition=nutrition,
                        shifts=shifts,
                        proteins=proteins.get,
                    ),
                )
                meals, rounds, repair_needed = repaired.meals, repaired.rounds, repaired.needed
        with self._step("verify"):
            check = check_plan(meals, profile, per_serving, nutrition, shifts)
            violations = tuple(
                violation
                for recipe_id in dict.fromkeys(meal.recipe_id for meal in meals)
                for violation in self._checker.check(recipes[recipe_id], forbidden)
            )
        return MealProposal(
            profile=profile,
            plan=MealPlan(
                slots=meals,
                totals=check.average_day,
                days=check.days,
                deviations=check.deviations,
                repair_rounds=rounds,
                repair_needed=repair_needed,
            ),
            rejected=tuple(rejected),
            violations=violations,
        )

    def ranking(
        self, profile: ClientProfile, slot: MealType, rejected: frozenset[str] = frozenset()
    ) -> tuple[RankedRecipe, ...]:
        """The slot's safe candidates as the planner ranks them, with each signal.

        Without a reranker, every signal but the dense one is 0.
        """
        query = self._query(profile, slot, rejected)
        forbidden = self._checker.compile_constraints(profile)
        safe = self._safe_candidates(query, forbidden, [], minimum=0)
        if self._reranker is not None:
            return self._reranker.ranked(query, safe, profile)
        return tuple(
            RankedRecipe(
                recipe_id=item.recipe_id,
                score=item.score,
                dense=item.score,
                cross_encoder=0.0,
                nutrient_fit=0.0,
                preference=0.0,
            )
            for item in safe
        )

    def _safe_candidates(
        self,
        query: RetrievalQuery,
        forbidden: ForbiddenSet,
        rejected: list[Violation],
        *,
        minimum: int,
    ) -> tuple[ScoredRecipe, ...]:
        with self._step("retrieve"):
            hits = self._retriever.retrieve(query)
        with self._step("filter"):
            safe = self._filter(hits, forbidden, rejected)
        if len(safe) < minimum and len(hits) == query.k:
            # The safe recipes the conflict check counted are further down the ranking.
            wider = query.model_copy(update={"k": _EVERY_RECIPE})
            with self._step("retrieve"):
                hits = self._retriever.retrieve(wider)
            with self._step("filter"):
                safe = self._filter(hits, forbidden, rejected)
        return safe

    def _filter(
        self,
        hits: tuple[ScoredRecipe, ...],
        forbidden: ForbiddenSet,
        rejected: list[Violation],
    ) -> tuple[ScoredRecipe, ...]:
        safe: list[ScoredRecipe] = []
        for hit in hits:
            violations = self._checker.check(self._recipes[hit.recipe_id], forbidden)
            if violations:
                rejected.extend(v for v in violations if v not in rejected)
            else:
                safe.append(hit)
        return tuple(safe)

    def _query(
        self, profile: ClientProfile, slot: MealType, rejected: frozenset[str]
    ) -> RetrievalQuery:
        embeddings = self._settings.embeddings
        return RetrievalQuery(
            slot=slot,
            text=query_text(embeddings, DIET_LABELS[profile.diet], slot),
            k=self._settings.planning.retrieval_k,
            preference_texts=tuple(
                preference_text(embeddings, tag, slot)
                for tag in PREFERENCE_TAGS
                if tag in profile.preferences
            ),
            rejected=frozenset(base_recipe(item) for item in rejected),
        )

    def _wishes(
        self,
        edits: PlanEdits,
        ranked: Mapping[MealType, tuple[ScoredRecipe, ...]],
        recipes: Mapping[str, Recipe],
    ) -> dict[tuple[int, MealType], frozenset[str]]:
        wishes: dict[tuple[int, MealType], frozenset[str]] = {}
        for wish in edits.wishes:
            wanted = {member for kg_id in wish.ingredients for member in self._members(kg_id)}
            wishes[(wish.day, wish.slot)] = frozenset(
                item.recipe_id
                for item in ranked.get(wish.slot, ())
                if (wish.tags & recipes[item.recipe_id].tags)
                or any(line.kg_id in wanted for line in recipes[item.recipe_id].ingredients)
            )
        return wishes

    def _variant_proteins(self, edits: PlanEdits) -> dict[str, str | None]:
        return {variant.id: main_protein(variant, self._table) for variant in edits.variants}
