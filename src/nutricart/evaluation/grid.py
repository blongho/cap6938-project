# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""A stress benchmark of the planning core: every diet with every set of up to N allergens.

The 120-note benchmark measures the whole pipeline on realistic notes; this grid measures the
part after the dietitian confirms a profile, at a scale the notes cannot reach. Each profile
is planned with :meth:`NutriCartService.plan_confirmed`, the demo's own path, with no model
call. Every planned week, and every recipe of the library for every profile, is then judged by
:class:`IndependentOracle`, which reads the knowledge graph's YAML files itself and shares no
reasoning code with :mod:`nutricart.kg`, so the system does not grade its own safety.

The grid is a coverage test, not a sample of clients: each combination appears once, so its
rates are not real-world rates. What it supports is the invariant (no unsafe week, no missed
allergen) and a map of where the recipe library runs out.
"""

import statistics
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from itertools import combinations
from pathlib import Path
from typing import Any, Final

import yaml

from nutricart.domain.models import ClientProfile, MealType, PlanResult, Recipe

_MEAL_TYPES: Final[tuple[MealType, ...]] = ("breakfast", "lunch", "dinner")
_HUNDRED: Final = Decimal(100)


class IndependentOracle:
    """Which ingredients a diet and a set of allergens forbid, from the YAML files alone.

    An ingredient carries an allergen or breaks a diet when it, or anything it is a kind of
    or is made from, says so. A diet also forbids what every diet it includes forbids. An
    ingredient the graph does not know is forbidden whatever the profile, as the system's
    own rule fails closed. Only the mapping from a recipe line's name to a graph id is
    borrowed from the system (``resolve``); the reasoning is this class's own.
    """

    def __init__(self, kg_dir: Path, resolve: Callable[[str], str | None]) -> None:
        """Read ``ingredients.yaml``, ``allergens.yaml`` and ``diets.yaml`` from ``kg_dir``."""
        ingredients = _load(kg_dir / "ingredients.yaml")["ingredients"]
        diets = _load(kg_dir / "diets.yaml")["diets"]
        self.allergen_ids = tuple(
            str(a["id"]) for a in _load(kg_dir / "allergens.yaml")["allergens"]
        )
        self.diet_ids = tuple(str(d["id"]) for d in diets)
        self._parents: dict[str, tuple[str, ...]] = {}
        self._own_allergens: dict[str, frozenset[str]] = {}
        self._own_diets: dict[str, frozenset[str]] = {}
        for entry in ingredients:
            node = str(entry["id"])
            self._parents[node] = tuple(
                str(p) for p in (*entry.get("is_a", ()), *entry.get("derived_from", ()))
            )
            self._own_allergens[node] = frozenset(map(str, entry.get("contains_allergen", ())))
            self._own_diets[node] = frozenset(map(str, entry.get("violates_diet", ())))
        self._includes = {str(d["id"]): tuple(map(str, d.get("includes", ()))) for d in diets}
        self._resolve = resolve
        self._allergen_memo: dict[str, frozenset[str]] = {}
        self._diet_memo: dict[str, frozenset[str]] = {}

    @property
    def known(self) -> frozenset[str]:
        """Every ingredient id the graph defines."""
        return frozenset(self._parents)

    def diets_in_force(self, diet: str) -> frozenset[str]:
        """The diet and every diet it includes, transitively."""
        seen: set[str] = set()
        stack = [diet]
        while stack:
            current = stack.pop()
            if current not in seen:
                seen.add(current)
                stack.extend(self._includes.get(current, ()))
        return frozenset(seen)

    def allergens_of(self, node: str) -> frozenset[str]:
        """Every allergen class ``node`` carries, through its ancestors."""
        return self._inherited(node, self._own_allergens, self._allergen_memo, frozenset())

    def diets_broken_by(self, node: str) -> frozenset[str]:
        """Every diet ``node`` breaks, through its ancestors."""
        return self._inherited(node, self._own_diets, self._diet_memo, frozenset())

    def forbidden(self, diet: str, allergens: Iterable[str]) -> frozenset[str]:
        """The known ingredient ids the profile forbids."""
        wanted, in_force = frozenset(allergens), self.diets_in_force(diet)
        return frozenset(
            node
            for node in self._parents
            if self.allergens_of(node) & wanted or self.diets_broken_by(node) & in_force
        )

    def recipe_safe(self, recipe: Recipe, forbidden: frozenset[str]) -> bool:
        """Whether no line of ``recipe`` is forbidden or unknown."""
        for line in recipe.ingredients:
            ids = {line.kg_id} if line.kg_id is not None else set()
            if (resolved := self._resolve(line.name)) is not None:
                ids.add(resolved)
            if not ids or ids - self.known or ids & forbidden:
                return False
        return True

    def _inherited(
        self,
        node: str,
        own: Mapping[str, frozenset[str]],
        memo: dict[str, frozenset[str]],
        visiting: frozenset[str],
    ) -> frozenset[str]:
        if node in memo:
            return memo[node]
        if node in visiting:
            return frozenset()
        found = set(own.get(node, ()))
        for parent in self._parents.get(node, ()):
            found |= self._inherited(parent, own, memo, visiting | {node})
        memo[node] = frozenset(found)
        return memo[node]


def _load(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as handle:
        data = yaml.safe_load(handle)
    if not isinstance(data, dict):
        raise ValueError(f"{path.name} is not a mapping")
    return data


def grid_profiles(
    diets: Sequence[str],
    allergens: Sequence[str],
    energies: Sequence[int],
    *,
    max_allergens: int,
    servings: int,
) -> list[ClientProfile]:
    """Every diet with every set of up to ``max_allergens`` allergens, at every energy target.

    Three meals on all seven days; the order is fixed, so every run plans the same grid.
    """
    sets = [
        frozenset(chosen)
        for size in range(max_allergens + 1)
        for chosen in combinations(sorted(allergens), size)
    ]
    return [
        ClientProfile(
            servings=servings,
            kcal_per_day=kcal,
            diet=diet,  # type: ignore[arg-type]
            allergens=chosen,  # type: ignore[arg-type]
            meal_slots=dict.fromkeys(_MEAL_TYPES, 7),
        )
        for diet in diets
        for chosen in sets
        for kcal in energies
    ]


@dataclass(frozen=True, slots=True)
class GridRow:
    """One profile's outcome."""

    diet: str
    allergens: tuple[str, ...]
    kcal: int
    status: str
    seconds: float
    unsafe: bool
    days: int
    days_within: int
    repeated: int
    min_scale: Decimal | None
    max_scale: Decimal | None
    safe_counts: dict[MealType, int]
    justified: bool | None


def score_plan(
    profile: ClientProfile,
    result: PlanResult,
    *,
    seconds: float,
    recipes: Mapping[str, Recipe],
    oracle: IndependentOracle,
    forbidden: frozenset[str],
    safe_counts: dict[MealType, int],
    coverage_min: Mapping[MealType, int],
    tolerance_pct: Decimal,
) -> GridRow:
    """Judge one profile's result with the oracle and the plan's own day totals."""
    plan = result.plan if result.status == "ok" else None
    unsafe, days, within, repeated = False, 0, 0, 0
    scales: list[Decimal] = []
    if plan is not None:
        ids = [meal.recipe_id for meal in plan.slots]
        unsafe = any(not oracle.recipe_safe(recipes[rid], forbidden) for rid in ids)
        repeated = sum(count - 1 for count in Counter(ids).values() if count > 1)
        scales = [meal.scale for meal in plan.slots]
        for day in plan.days:
            days += 1
            if abs(day.totals.kcal - day.target_kcal) * _HUNDRED <= tolerance_pct * day.target_kcal:
                within += 1
    justified = (
        None
        if result.status == "ok"
        else any(safe_counts[meal] < coverage_min[meal] for meal in _MEAL_TYPES)
    )
    return GridRow(
        diet=profile.diet,
        allergens=tuple(sorted(profile.allergens)),
        kcal=profile.kcal_per_day,
        status=result.status,
        seconds=seconds,
        unsafe=unsafe,
        days=days,
        days_within=within,
        repeated=repeated,
        min_scale=min(scales) if scales else None,
        max_scale=max(scales) if scales else None,
        safe_counts=safe_counts,
        justified=justified,
    )


def plan_grid(
    profiles: Sequence[ClientProfile],
    plan: Callable[[ClientProfile], PlanResult],
    *,
    recipes: Mapping[str, Recipe],
    oracle: IndependentOracle,
    coverage_min: Mapping[MealType, int],
    tolerance_pct: Decimal,
    progress: Callable[[int], None] | None = None,
) -> list[GridRow]:
    """Plan every profile and judge it; a crash is recorded as status ``exception``."""
    rows: list[GridRow] = []
    cache: dict[tuple[str, frozenset[str]], tuple[frozenset[str], dict[MealType, int]]] = {}
    for index, profile in enumerate(profiles):
        key = (profile.diet, frozenset(profile.allergens))
        if key not in cache:
            forbidden = oracle.forbidden(profile.diet, profile.allergens)
            counts = {
                meal: sum(
                    1
                    for recipe in recipes.values()
                    if meal in recipe.meal_types and oracle.recipe_safe(recipe, forbidden)
                )
                for meal in _MEAL_TYPES
            }
            cache[key] = (forbidden, counts)
        forbidden, counts = cache[key]
        started = time.perf_counter()
        try:
            result = plan(profile)
        except Exception:
            rows.append(
                GridRow(
                    diet=profile.diet,
                    allergens=tuple(sorted(profile.allergens)),
                    kcal=profile.kcal_per_day,
                    status="exception",
                    seconds=time.perf_counter() - started,
                    unsafe=False,
                    days=0,
                    days_within=0,
                    repeated=0,
                    min_scale=None,
                    max_scale=None,
                    safe_counts=counts,
                    justified=None,
                )
            )
            continue
        rows.append(
            score_plan(
                profile,
                result,
                seconds=time.perf_counter() - started,
                recipes=recipes,
                oracle=oracle,
                forbidden=forbidden,
                safe_counts=counts,
                coverage_min=coverage_min,
                tolerance_pct=tolerance_pct,
            )
        )
        if progress is not None:
            progress(index + 1)
    return rows


@dataclass(frozen=True, slots=True)
class Agreement:
    """The system's recipe filter against the oracle, over every (profile, recipe) pair.

    A rejection is the positive class: ``caught`` are recipes both reject (true positives),
    ``missed`` the oracle rejects but the system allows (false negatives), ``false_alarms``
    the reverse (false positives), and ``cleared`` both allow (true negatives).
    """

    pairs: int
    caught: int
    missed: int
    false_alarms: int
    cleared: int
    examples: tuple[str, ...]


def filter_agreement(
    combos: Iterable[tuple[str, frozenset[str]]],
    recipes: Mapping[str, Recipe],
    oracle: IndependentOracle,
    system_rejects: Callable[[ClientProfile, Recipe], bool],
) -> Agreement:
    """Count recipes the system allows but the oracle forbids (missed), and the reverse."""
    pairs = caught = missed = alarms = cleared = 0
    examples: list[str] = []
    for diet, allergens in combos:
        profile = ClientProfile(
            servings=1,
            kcal_per_day=2000,
            diet=diet,  # type: ignore[arg-type]
            allergens=allergens,  # type: ignore[arg-type]
            meal_slots=dict.fromkeys(_MEAL_TYPES, 7),
        )
        forbidden = oracle.forbidden(diet, allergens)
        for recipe in recipes.values():
            pairs += 1
            oracle_rejects = not oracle.recipe_safe(recipe, forbidden)
            rejected = system_rejects(profile, recipe)
            if oracle_rejects and not rejected:
                missed += 1
                if len(examples) < 10:
                    examples.append(f"{diet}+{'/'.join(sorted(allergens))}: {recipe.id}")
            elif rejected and not oracle_rejects:
                alarms += 1
            elif rejected:
                caught += 1
            else:
                cleared += 1
    return Agreement(
        pairs=pairs,
        caught=caught,
        missed=missed,
        false_alarms=alarms,
        cleared=cleared,
        examples=tuple(examples),
    )


def classification(agreement: Agreement) -> dict[str, float | None]:
    """Precision, recall, F1, specificity and accuracy of the filter, rejection positive."""
    tp, fn, fp, tn = agreement.caught, agreement.missed, agreement.false_alarms, agreement.cleared

    def ratio(part: int, whole: int) -> float | None:
        return round(part / whole, 4) if whole else None

    precision, recall = ratio(tp, tp + fp), ratio(tp, tp + fn)
    f1 = (
        round(2 * precision * recall / (precision + recall), 4)
        if precision is not None and recall is not None and precision + recall
        else None
    )
    return {
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "specificity": ratio(tn, tn + fp),
        "accuracy": ratio(tp + tn, agreement.pairs),
    }


def summarize(rows: Sequence[GridRow], agreement: Agreement) -> dict[str, Any]:
    """Headline metrics, and the same broken down by allergen count, diet and energy."""

    def block(group: Sequence[GridRow]) -> dict[str, Any]:
        planned = [r for r in group if r.status == "ok"]
        refused = [r for r in group if r.status in ("needs_clarification", "infeasible")]
        days = sum(r.days for r in planned)
        return {
            "profiles": len(group),
            "planned": len(planned),
            "asked": sum(r.status == "needs_clarification" for r in group),
            "infeasible": sum(r.status == "infeasible" for r in group),
            "errors": sum(r.status in ("error", "exception") for r in group),
            "refusals_justified": sum(bool(r.justified) for r in refused),
            "unsafe_weeks": sum(r.unsafe for r in planned),
            "days": days,
            "days_within_tolerance": sum(r.days_within for r in planned),
            "weeks_within_tolerance": sum(r.days and r.days_within == r.days for r in planned),
            "weeks_with_repeats": sum(r.repeated > 0 for r in planned),
        }

    def by(key: Callable[[GridRow], object]) -> dict[str, Any]:
        groups: dict[str, list[GridRow]] = {}
        for row in rows:
            groups.setdefault(str(key(row)), []).append(row)
        return {name: block(group) for name, group in groups.items()}

    seconds = sorted(r.seconds for r in rows)
    scales = [s for r in rows for s in (r.min_scale, r.max_scale) if s is not None]
    return {
        "overall": block(rows),
        "by_allergen_count": by(lambda r: len(r.allergens)),
        "by_diet": by(lambda r: r.diet),
        "by_energy": by(lambda r: r.kcal),
        "filter_agreement": {
            "pairs": agreement.pairs,
            "true_positives": agreement.caught,
            "missed_allergens": agreement.missed,
            "false_alarms": agreement.false_alarms,
            "true_negatives": agreement.cleared,
            **classification(agreement),
            "missed_examples": list(agreement.examples),
        },
        "portion_scale": {
            "min": str(min(scales)) if scales else None,
            "max": str(max(scales)) if scales else None,
        },
        "seconds_p50": round(statistics.median(seconds), 3) if seconds else None,
        "seconds_p95": round(seconds[int(0.95 * (len(seconds) - 1))], 3) if seconds else None,
    }
