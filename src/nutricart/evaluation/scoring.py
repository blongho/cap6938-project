# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Scores one system's answer to one note against the note's gold annotations.

Both systems are judged by the same code: the knowledge-graph checker for safety and the
verifier for nutrition, always against the gold profile. A plan is never judged against the
system's own reading of the note, because a misread note is exactly what must be caught.
"""

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal

from nutricart.config import NutritionSettings, ShoppingSettings
from nutricart.domain.errors import ConfigError
from nutricart.domain.models import (
    BaselinePlan,
    ClientProfile,
    FieldCounts,
    GoldProfile,
    IngredientLine,
    IngredientNutrition,
    MealType,
    PlannedMeal,
    PlanResult,
    Recipe,
    ShoppingList,
    Violation,
)
from nutricart.kg.loader import KnowledgeGraph, normalize_name
from nutricart.kg.reasoner import KnowledgeGraphChecker
from nutricart.nutrition.verifier import check_plan, recipe_per_serving

BASELINE_SOURCE = "A0 single-prompt baseline"
BASELINE_LICENSE = "NOASSERTION"


@dataclass(frozen=True, slots=True)
class PlanScore:
    """How one week fares against a gold profile."""

    violations: tuple[Violation, ...]
    safe: bool
    verifiable: bool
    within_tolerance: bool | None
    slots_complete: bool
    list_complete: bool

    @property
    def success(self) -> bool:
        """Safe, checkable, within tolerance, every requested meal planned, a full list."""
        return (
            self.safe
            and self.verifiable
            and self.within_tolerance is True
            and self.slots_complete
            and self.list_complete
        )


class Scorer:
    """Judges weeks with the knowledge graph, the nutrient table and the verifier's settings."""

    def __init__(
        self,
        kg: KnowledgeGraph,
        table: Mapping[str, IngredientNutrition],
        nutrition: NutritionSettings,
        shopping: ShoppingSettings,
    ) -> None:
        """Create a scorer; it holds no state between notes.

        ``shopping.not_bought`` names foods no list needs to buy, such as tap water.
        """
        self._kg = kg
        self._checker = KnowledgeGraphChecker(kg)
        self._table = table
        self._nutrition = nutrition
        self._not_bought = frozenset(shopping.not_bought)

    def week(
        self,
        meals: Sequence[PlannedMeal],
        recipes: Mapping[str, Recipe],
        gold: ClientProfile,
        bought: Iterable[str],
    ) -> PlanScore:
        """Score planned meals, the recipes they name and the foods the list buys.

        ``bought`` holds the list's foods as knowledge-graph ids or, for a food the graph
        does not know, its normalized name.
        """
        forbidden = self._checker.compile_constraints(gold)
        used = {meal.recipe_id: recipes[meal.recipe_id] for meal in meals}
        violations = tuple(
            violation
            for recipe in used.values()
            for violation in self._checker.check(recipe, forbidden)
        )
        planned = Counter(slot for _, slot in {(meal.day, meal.slot) for meal in meals})
        needed = {
            self.food(line) for recipe in used.values() for line in recipe.ingredients
        } - self._not_bought
        return PlanScore(
            violations=violations,
            safe=not any(item.rule != "unknown_ingredient" for item in violations),
            verifiable=not any(item.rule == "unknown_ingredient" for item in violations),
            within_tolerance=self._within_tolerance(meals, used, gold),
            slots_complete=bool(meals)
            and all(planned.get(slot, 0) >= days for slot, days in gold.meal_slots.items()),
            list_complete=needed <= set(bought),
        )

    def food(self, line: IngredientLine) -> str:
        """A line's food: its knowledge-graph id, or its normalized name when it has none."""
        return line.kg_id or self._kg.resolve(line.name) or normalize_name(line.name)

    def bought(self, shopping: ShoppingList) -> set[str]:
        """The foods a NutriCart shopping list buys."""
        return {
            item.kg_id or self._kg.resolve(item.name) or normalize_name(item.name)
            for item in shopping.items
        }

    def _within_tolerance(
        self, meals: Sequence[PlannedMeal], recipes: Mapping[str, Recipe], gold: ClientProfile
    ) -> bool | None:
        """Whether the week meets the gold targets; ``None`` when a food has no nutrients."""
        try:
            per_serving = {
                key: recipe_per_serving(recipe, self._table) for key, recipe in recipes.items()
            }
        except ConfigError:
            return None
        return check_plan(meals, gold, per_serving, self._nutrition).within_tolerance

    def nutricart(
        self, result: PlanResult, recipes: Mapping[str, Recipe], gold: ClientProfile
    ) -> PlanScore:
        """Score a NutriCart plan; the result must carry a plan and a list."""
        if result.plan is None or result.shopping_list is None:
            raise ValueError("only a result with a plan and a list can be scored")
        return self.week(result.plan.slots, recipes, gold, self.bought(result.shopping_list))

    def baseline(self, plan: BaselinePlan, gold: ClientProfile) -> PlanScore:
        """Score the baseline's week as if each meal were a one-serving recipe."""
        recipes: dict[str, Recipe] = {}
        meals: list[PlannedMeal] = []
        for meal in plan.meals:
            recipe_id = f"a0-{meal.day}-{meal.slot}-{len(meals) + 1}"
            recipes[recipe_id] = Recipe(
                id=recipe_id,
                title=meal.title,
                meal_types=frozenset({meal.slot}),
                servings=1,
                ingredients=tuple(
                    IngredientLine(
                        raw=f"{item.grams} g {item.name}",
                        name=item.name,
                        quantity=Decimal(item.grams),
                        unit="g",
                        kg_id=self._kg.resolve(item.name),
                    )
                    for item in meal.ingredients
                ),
                source=BASELINE_SOURCE,
                license=BASELINE_LICENSE,
            )
            meals.append(
                PlannedMeal(day=meal.day, slot=meal.slot, recipe_id=recipe_id, scale=Decimal(1))
            )
        bought = {
            self._kg.resolve(item.name) or normalize_name(item.name) for item in plan.shopping_list
        }
        return self.week(meals, recipes, gold, bought)


def supports(
    profile: ClientProfile,
    recipes: Iterable[Recipe],
    checker: KnowledgeGraphChecker,
    minimum: Mapping[MealType, int],
) -> bool:
    """Whether a library holds enough recipes the profile allows for every meal it plans."""
    forbidden = checker.compile_constraints(profile)
    allowed = [recipe for recipe in recipes if not checker.check(recipe, forbidden)]
    return all(
        sum(slot in recipe.meal_types for recipe in allowed) >= minimum.get(slot, 1)
        for slot, days in profile.meal_slots.items()
        if days
    )


def profile_facts(profile: ClientProfile) -> dict[str, frozenset[str]]:
    """The facts of a profile, grouped by field, for field-level precision and recall."""
    macros = profile.macro_targets.model_dump(mode="json") if profile.macro_targets else {}
    return {
        "servings": frozenset({str(profile.servings)}),
        "kcal_per_day": frozenset({str(profile.kcal_per_day)}),
        "diet": frozenset({profile.diet}),
        "allergens": frozenset(profile.allergens),
        "exclusions": frozenset(profile.exclusions),
        "meal_slots": frozenset(
            f"{slot}={days}" for slot, days in profile.meal_slots.items() if days
        ),
        "meals_cover_day": frozenset({str(profile.meals_cover_day).lower()}),
        "macro_targets": frozenset(
            f"{name}={value}" for name, value in macros.items() if value is not None
        ),
        "preferences": frozenset(profile.preferences),
    }


def profile_counts(parsed: ClientProfile | None, gold: GoldProfile) -> dict[str, FieldCounts]:
    """Right, predicted and gold facts per field. A missing side contributes no facts."""
    predicted = profile_facts(parsed) if parsed is not None else {}
    expected = profile_facts(gold.profile) if gold.profile is not None else {}
    return {
        field: FieldCounts(
            correct=len(predicted.get(field, frozenset()) & expected.get(field, frozenset())),
            predicted=len(predicted.get(field, frozenset())),
            gold=len(expected.get(field, frozenset())),
        )
        for field in sorted({*predicted, *expected})
    }
