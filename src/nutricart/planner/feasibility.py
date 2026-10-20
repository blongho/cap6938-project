# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Conflict detection: whether a profile's restrictions leave enough safe recipes to plan.

It runs before retrieval, over the whole library, so a profile that cannot be planned gets a
question rather than a bad plan or a bare "too few recipes". Two things are checked:

* **Enough recipes.** Each meal slot needs a different safe recipe for every day it is
  planned, and recipes cannot repeat across slots either.
* **Reachable energy.** Even the most filling safe recipes, at the largest portion, must
  reach the day's energy target, and the lightest, at the smallest portion, must not exceed
  it, within tolerance.

When either fails, each restriction is relaxed in turn (an allergen, an exclusion, or the
diet to the next looser one) to find those whose relaxation alone would make room. The
question names them, most helpful first. The knowledge graph decides what each restriction
removes and the question is a template, so no language model takes part.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Final, get_args

from nutricart.config import Settings
from nutricart.domain.errors import ConstraintConflict
from nutricart.domain.models import ClientProfile, MealType, NutrientTotals, Recipe
from nutricart.domain.vocabulary import ALLERGEN_LABELS, DIET_LABELS
from nutricart.nutrition.shares import energy_shares
from nutricart.ports.checker import Checker

_SLOTS: Final[tuple[MealType, ...]] = get_args(MealType)
_HUNDRED: Final = Decimal(100)
_SHOWN: Final = 4
_ASK: Final = (
    "Too few safe recipes are left to plan this week. Can one of these be relaxed: {}? "
    "Planning fewer meals would also help."
)
_PLURAL: Final[dict[MealType, str]] = {
    "breakfast": "breakfasts",
    "lunch": "lunches",
    "dinner": "dinners",
    "snack": "snacks",
}
_ASK_NONE: Final = (
    "Too few safe recipes are left to plan this week, and relaxing any single restriction "
    "would not be enough. Plan fewer meals, or review the restrictions?"
)


@dataclass(frozen=True, slots=True)
class _Relaxation:
    name: str
    profile: ClientProfile


class FeasibilityCheck:
    """Checks a profile against the whole library before anything is retrieved."""

    def __init__(
        self,
        checker: Checker,
        recipes: Mapping[str, Recipe],
        per_serving: Mapping[str, NutrientTotals],
        settings: Settings,
        looser_diet: Callable[[str], str],
    ) -> None:
        """Create the check.

        Args:
            checker: The knowledge-graph checker.
            recipes: Every recipe in the library, by id.
            per_serving: Energy of one serving of each recipe.
            settings: Portion bounds, energy shares and tolerance.
            looser_diet: The diet one step looser than a given diet.
        """
        self._checker = checker
        self._recipes = recipes
        self._per_serving = per_serving
        self._settings = settings
        self._looser_diet = looser_diet

    def check(
        self,
        profile: ClientProfile,
        needed: Mapping[MealType, int],
        *,
        unavailable: frozenset[str] = frozenset(),
    ) -> None:
        """Raise when the profile cannot be planned; return quietly when it can.

        Args:
            profile: The profile to plan.
            needed: Meals still to fill per slot.
            unavailable: Recipes that cannot fill them: rejected ones, or ones already
                placed elsewhere in the week.

        Raises:
            ConstraintConflict: Too few safe recipes, or an unreachable energy target.
                ``message`` is the question to ask; ``errors["constraints"]`` says why, and
                what each helpful relaxation would free.
        """
        safe = self._safe(profile, unavailable)
        problems = self._problems(profile, needed, safe)
        if not problems:
            return
        helpful: list[tuple[int, str, str]] = []
        for relaxation in self._relaxations(profile):
            freed = self._safe(relaxation.profile, unavailable)
            if self._problems(relaxation.profile, needed, freed):
                continue
            gained = {
                slot: len(freed[slot]) - len(safe[slot]) for slot in _SLOTS if needed.get(slot)
            }
            summary = " and ".join(
                f"{count} more {slot}" for slot, count in gained.items() if count > 0
            )
            helpful.append(
                (
                    -sum(gained.values()),
                    relaxation.name,
                    f"Without {relaxation.name}, {summary or 'enough'} recipes would be safe.",
                )
            )
        helpful.sort()
        names = [name for _, name, _ in helpful[:_SHOWN]]
        question = _ASK.format(_join(names)) if names else _ASK_NONE
        raise ConstraintConflict(
            question, errors={"constraints": [*problems, *(line for *_, line in helpful)]}
        )

    def _safe(
        self, profile: ClientProfile, unavailable: frozenset[str]
    ) -> dict[MealType, set[str]]:
        forbidden = self._checker.compile_constraints(profile)
        usable = {
            recipe_id
            for recipe_id, recipe in self._recipes.items()
            if recipe_id not in unavailable and not self._checker.check(recipe, forbidden)
        }
        return {
            slot: {item for item in usable if slot in self._recipes[item].meal_types}
            for slot in _SLOTS
        }

    def _problems(
        self,
        profile: ClientProfile,
        needed: Mapping[MealType, int],
        safe: Mapping[MealType, set[str]],
    ) -> list[str]:
        problems = [
            f"Only {len(safe[slot])} safe {slot} recipes are left for {count} {_PLURAL[slot]}."
            for slot, count in needed.items()
            if count > len(safe[slot])
        ]
        wanted = sum(needed.values())
        pooled = set().union(*(safe[slot] for slot, count in needed.items() if count))
        if not problems and len(pooled) < wanted:
            problems.append(
                f"Only {len(pooled)} different safe recipes are left for {wanted} meals."
            )
        return problems or self._energy_problems(profile, needed, safe)

    def _energy_problems(
        self,
        profile: ClientProfile,
        needed: Mapping[MealType, int],
        safe: Mapping[MealType, set[str]],
    ) -> list[str]:
        planning, nutrition = self._settings.planning, self._settings.nutrition
        slots = [slot for slot, count in needed.items() if count and safe[slot]]
        if not slots:
            return []
        each = energy_shares(profile, nutrition)
        shares = sum((each[slot] for slot in slots), Decimal(0))
        target = Decimal(profile.kcal_per_day) * shares
        tolerance = target * Decimal(str(nutrition.energy_tolerance_pct)) / _HUNDRED
        kcal = {slot: [self._per_serving[item].kcal for item in safe[slot]] for slot in slots}
        largest = planning.largest_scale(whole_day=profile.meals_cover_day)
        most = sum(max(kcal[slot]) for slot in slots) * Decimal(str(largest))
        least = sum(min(kcal[slot]) for slot in slots) * Decimal(str(planning.scale_min))
        if most < target - tolerance:
            return [
                f"The safe recipes reach at most {most:.0f} kcal on a full day, "
                f"against a target of {target:.0f} kcal."
            ]
        if least > target + tolerance:
            return [
                f"The safe recipes give at least {least:.0f} kcal on a full day, "
                f"against a target of {target:.0f} kcal."
            ]
        return []

    def _relaxations(self, profile: ClientProfile) -> Sequence[_Relaxation]:
        relaxations = [
            _Relaxation(
                f"the allergy to {ALLERGEN_LABELS[allergen].lower()}",
                profile.model_copy(update={"allergens": profile.allergens - {allergen}}),
            )
            for allergen in sorted(profile.allergens)
        ]
        relaxations += [
            _Relaxation(
                f"the exclusion of {exclusion}",
                profile.model_copy(update={"exclusions": profile.exclusions - {exclusion}}),
            )
            for exclusion in sorted(profile.exclusions)
        ]
        if (looser := self._looser_diet(profile.diet)) != profile.diet:
            relaxations.append(
                _Relaxation(
                    f"the {DIET_LABELS[profile.diet].lower()} diet",
                    profile.model_copy(update={"diet": looser}),
                )
            )
        return relaxations


def _join(names: Sequence[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} or {names[-1]}"
