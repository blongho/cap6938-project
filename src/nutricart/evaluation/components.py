# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Component metrics that need no model: the safety checker and the list builder.

**Hidden allergens.** Each case is an ingredient name as a recipe might write it. For every
allergen class, a one-line recipe holding that name is checked against a profile with only
that allergen. A violation flags the class. Precision and recall are over (case, class)
pairs, so a negative case such as coconut for tree nuts costs precision if it is flagged. An
unresolved name is a violation for every class: the checker fails closed, and that is
scored, not excused. Such names are listed, and precision is also given without them, so
the report can separate the graph's coverage from its closure.

**Shopping lists.** Each gold week is fixed input. The builder's list is compared with the
gold needs by knowledge-graph ingredient: item F1 over the ingredients, and quantity
accuracy, the share of gold ingredients whose listed grams are within
:data:`QUANTITY_TOLERANCE` of the gold amounts converted to grams through the same nutrient
table the builder and verifier use. The builder states grams to
:data:`~nutricart.shopping.builder.GRAM_STEP`, so half a step is allowed as rounding: a
pinch of pepper is 0.36 g, listed as 0.4 g.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Final

from nutricart.config import ShoppingSettings
from nutricart.domain.errors import ConfigError
from nutricart.domain.models import (
    ClientProfile,
    GoldList,
    HiddenAllergenCase,
    IngredientLine,
    IngredientNutrition,
    MealPlan,
    NutrientTotals,
    Recipe,
)
from nutricart.domain.vocabulary import ALLERGEN_CLASSES
from nutricart.kg.reasoner import KnowledgeGraphChecker
from nutricart.shopping.builder import GRAM_STEP, build_shopping_list

# The plan's definition of quantity accuracy (PROJECT_PLAN.md, §5); not a tunable.
QUANTITY_TOLERANCE: Final = Decimal("0.05")
_ZERO: Final = NutrientTotals(
    kcal=Decimal(0), protein_g=Decimal(0), fat_g=Decimal(0), carb_g=Decimal(0)
)


@dataclass(frozen=True, slots=True)
class AllergenScore:
    """Hidden-allergen detection over (case, allergen class) pairs.

    ``unresolved`` lists the cases whose name the checker could not resolve; failing closed,
    it flagged every class for them. ``resolved_*`` count only the other cases.
    """

    checker: str
    cases: int
    true_positives: int
    false_positives: int
    false_negatives: int
    missed: tuple[tuple[str, str], ...]
    false_alarms: tuple[tuple[str, str], ...]
    unresolved: tuple[str, ...]
    resolved_true_positives: int
    resolved_false_positives: int

    @property
    def precision(self) -> float | None:
        """Flags that were right; ``None`` when nothing was flagged."""
        return _share(self.true_positives, self.true_positives + self.false_positives)

    @property
    def recall(self) -> float | None:
        """Allergens that were flagged; ``None`` when no case has one."""
        return _share(self.true_positives, self.true_positives + self.false_negatives)

    @property
    def resolved_precision(self) -> float | None:
        """Precision over the resolved cases: the closure, without the graph's coverage."""
        return _share(
            self.resolved_true_positives,
            self.resolved_true_positives + self.resolved_false_positives,
        )


def _share(part: int, whole: int) -> float | None:
    return part / whole if whole else None


def allergen_score(
    name: str, checker: KnowledgeGraphChecker, cases: Sequence[HiddenAllergenCase]
) -> AllergenScore:
    """Score one checker on the hidden-allergen cases."""
    counts = {"tp": 0, "fp": 0, "fn": 0, "resolved_tp": 0, "resolved_fp": 0}
    missed: list[tuple[str, str]] = []
    false_alarms: list[tuple[str, str]] = []
    unresolved: list[str] = []
    for case in cases:
        recipe = _one_line(case.ingredient)
        known = True
        for allergen in ALLERGEN_CLASSES:
            profile = ClientProfile(
                servings=1,
                kcal_per_day=2000,
                diet="omnivore",
                allergens=frozenset({allergen}),
                meal_slots={"dinner": 1},
            )
            violations = checker.check(recipe, checker.compile_constraints(profile))
            known = known and all(item.rule != "unknown_ingredient" for item in violations)
            flagged, present = bool(violations), allergen in case.allergens
            if flagged and present:
                counts["tp"] += 1
            elif flagged:
                counts["fp"] += 1
                false_alarms.append((case.id, allergen))
            elif present:
                counts["fn"] += 1
                missed.append((case.id, allergen))
            if known and flagged:
                counts["resolved_tp" if present else "resolved_fp"] += 1
        if not known:
            unresolved.append(case.id)
    return AllergenScore(
        checker=name,
        cases=len(cases),
        true_positives=counts["tp"],
        false_positives=counts["fp"],
        false_negatives=counts["fn"],
        missed=tuple(missed),
        false_alarms=tuple(false_alarms),
        unresolved=tuple(unresolved),
        resolved_true_positives=counts["resolved_tp"],
        resolved_false_positives=counts["resolved_fp"],
    )


def _one_line(ingredient: str) -> Recipe:
    """A recipe of one line, written as the case writes it and left for the graph to resolve."""
    return Recipe(
        id="hidden-allergen-case",
        title=ingredient,
        meal_types=frozenset({"dinner"}),
        servings=1,
        ingredients=(
            IngredientLine(raw=ingredient, name=ingredient, quantity=Decimal(1), unit="g"),
        ),
        source="benchmark",
        license="CC-BY-4.0",
    )


@dataclass(frozen=True, slots=True)
class ListScore:
    """The list builder on one gold week."""

    case_id: str
    gold: int
    listed: int
    matched: int
    within_tolerance: int
    off: tuple[str, ...]

    @property
    def f1(self) -> float:
        """Item F1 over knowledge-graph ingredients."""
        total = self.gold + self.listed
        return 2 * self.matched / total if total else 1.0


def list_score(
    case: GoldList,
    *,
    recipes: Mapping[str, Recipe],
    table: Mapping[str, IngredientNutrition],
    name_of: Callable[[str], str],
    settings: ShoppingSettings,
) -> ListScore:
    """Build the gold week's list and compare it with the gold needs.

    Raises:
        ConfigError: A gold amount is in a unit the nutrient table has no weight for.
    """
    plan = MealPlan(slots=case.meals, totals=_ZERO)
    built = build_shopping_list(
        plan,
        servings=case.servings,
        recipes=recipes,
        table=table,
        name_of=name_of,
        settings=settings,
    )
    listed = {item.kg_id or f"name:{item.name}": item for item in built.items}
    gold = {need.kg_id: _grams(need.kg_id, need.amounts, table) for need in case.needs}
    matched = set(listed) & set(gold)
    off = sorted(
        kg_id
        for kg_id in matched
        if abs((listed[kg_id].grams or Decimal(0)) - gold[kg_id])
        > max(QUANTITY_TOLERANCE * gold[kg_id], GRAM_STEP / 2)
    )
    return ListScore(
        case_id=case.id,
        gold=len(gold),
        listed=len(listed),
        matched=len(matched),
        within_tolerance=len(matched) - len(off),
        off=tuple(off),
    )


def _grams(
    kg_id: str, amounts: Mapping[str, Decimal], table: Mapping[str, IngredientNutrition]
) -> Decimal:
    total = Decimal(0)
    for unit, amount in amounts.items():
        if unit == "g":
            total += amount
            continue
        row = table.get(kg_id)
        weight = row.unit_weights.get(unit) if row is not None else None
        if weight is None:
            raise ConfigError(
                "A gold amount cannot be weighed.",
                errors={kg_id: [f"The nutrient table has no weight for one {unit}."]},
            )
        total += amount * weight.grams
    return total


def lists_summary(scores: Sequence[ListScore]) -> tuple[float | None, float | None]:
    """Micro item F1 and quantity accuracy over every week; ``None`` without weeks."""
    gold = sum(score.gold for score in scores)
    listed = sum(score.listed for score in scores)
    matched = sum(score.matched for score in scores)
    f1 = 2 * matched / (gold + listed) if gold + listed else None
    accuracy = sum(score.within_tolerance for score in scores) / gold if gold else None
    return f1, accuracy
