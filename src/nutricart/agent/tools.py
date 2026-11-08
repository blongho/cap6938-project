# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The agent's tools: each typed action applied to a session, through the same safety gate.

Every action that changes the week re-plans it with :class:`PlanEdits`, so each version goes
through retrieval, the knowledge-graph filter, portions, repair, the verifier, the final
safety re-check and the fail-closed ``PlanResult`` gate, exactly like a first plan. The model
only chooses actions and their arguments; it never edits a plan.

Safety is asymmetric:

* actions that tighten the profile (``add_exclusion``, ``set_diet``) apply at once, and every
  meal they make unsafe is re-planned, locked or not;
* ``relax`` changes nothing. It records a pending confirmation, which only
  :meth:`Toolbox.resolve`, called from the dietitian's click, can apply;
* a tightening is never undone by a failed re-plan, because undoing it would loosen.
"""

from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Final, get_args

from pydantic import ValidationError

from nutricart.agent.feedback import rejection_pattern
from nutricart.agent.session import DAY_NAMES, RevisionSession, meal_name
from nutricart.config import Settings
from nutricart.domain.models import (
    AddExclusion,
    Ask,
    ClientProfile,
    EnergyShift,
    Explain,
    ForbiddenSet,
    IngredientLine,
    IngredientNutrition,
    LockRecipe,
    MealRef,
    MealType,
    MealWish,
    PendingConfirmation,
    PlanAction,
    PlanEdits,
    PlannedMeal,
    PlanResult,
    PlanVersion,
    RankedRecipe,
    Recipe,
    Relax,
    RemoveIngredient,
    SetDiet,
    SetEnergy,
    SkipMeal,
    SwapRecipe,
    ToolOutcome,
    ToolStatus,
)
from nutricart.domain.vocabulary import ALLERGEN_LABELS, DIET_LABELS, RECIPE_TAG_LABELS
from nutricart.kg.loader import KnowledgeGraph, NodeKind, normalize_name
from nutricart.kg.reasoner import KnowledgeGraphChecker
from nutricart.nutrition.shares import energy_shares
from nutricart.nutrition.verifier import line_grams, recipe_per_serving
from nutricart.parser.profile import ProfileBuilder
from nutricart.planner.propose import VARIANT_SEPARATOR, base_recipe
from nutricart.planner.selector import main_protein
from nutricart.recipes.tags import tags_in

PlanFn = Callable[[ClientProfile, PlanEdits], PlanResult]
RankingFn = Callable[[ClientProfile, MealType, frozenset[str]], tuple[RankedRecipe, ...]]

_HUNDRED: Final = Decimal(100)
_STEP: Final = Decimal("0.01")
_GRAM: Final = Decimal(1)
_FACT: Final = 400
_LIST_SEPARATORS: Final = (",", " and ", " or ", "/", ";")
_NUTRIENTS: Final = ("kcal", "protein_g", "fat_g", "carb_g")
_TAG_LABELS: Final[dict[str, str]] = {str(tag): label for tag, label in RECIPE_TAG_LABELS.items()}
_DIET_LABELS: Final[dict[str, str]] = {str(diet): label for diet, label in DIET_LABELS.items()}
_ALLERGEN_LABELS: Final[dict[str, str]] = {str(a): label for a, label in ALLERGEN_LABELS.items()}


class Toolbox:
    """Applies actions to sessions. The caller holds the session's lock."""

    def __init__(
        self,
        *,
        kg: KnowledgeGraph,
        checker: KnowledgeGraphChecker,
        builder: ProfileBuilder,
        recipes: Mapping[str, Recipe],
        table: Mapping[str, IngredientNutrition],
        settings: Settings,
        ranking: RankingFn,
        looser_diet: Callable[[str], str],
    ) -> None:
        """Create the toolbox.

        Args:
            kg: The knowledge graph, for names, kinds and siblings.
            checker: The safety checker.
            builder: Maps a request's words onto the graph, as intake does.
            recipes: The recipe library.
            table: The nutrient table.
            settings: Agent, nutrition and intake settings.
            ranking: A slot's safe candidates as the planner ranks them.
            looser_diet: The diet one step looser than a given one.
        """
        self._kg = kg
        self._checker = checker
        self._builder = builder
        self._recipes = recipes
        self._table = table
        self._settings = settings
        self._ranking = ranking
        self._looser_diet = looser_diet

    def apply(self, session: RevisionSession, action: PlanAction, plan: PlanFn) -> ToolOutcome:
        """Run one action against the session; ``plan`` re-plans a week with edits."""
        match action:
            case SwapRecipe():
                return self._swap(session, action, plan)
            case RemoveIngredient():
                return self._remove(session, action, plan)
            case AddExclusion():
                return self._exclude(session, action, plan)
            case SetDiet():
                return self._set_diet(session, action, plan)
            case SetEnergy():
                return self._set_energy(session, action, plan)
            case LockRecipe():
                return self._lock(session, action)
            case SkipMeal():
                return self._skip(session, action, plan)
            case Explain():
                return self._explain(session, action)
            case Ask():
                return _outcome(action, "asked", action.question)
            case Relax():
                return self._relax(session, action)

    def describe(self, session: RevisionSession) -> str:
        """The plan as the model reads it: profile, week, shifts and pending confirmations."""
        version = session.current
        result = version.result
        lines = [f"[P] {self._profile_summary(session.profile)}"]
        status = f"Version {version.number}: {result.status}"
        if result.status != "ok":
            status += f" ({result.clarification or '; '.join(result.details)})"
        lines.append(status + ".")
        locked = {(ref.day, ref.slot) for ref in session.edits.locked}
        order = {slot: i for i, slot in enumerate(get_args(MealType))}
        meals = sorted(session.meals.values(), key=lambda m: (m.day, order[m.slot]))
        for meal in meals:
            recipe = self._recipe(session, meal.recipe_id)
            kcal = recipe_per_serving(recipe, self._table).kcal * meal.scale
            note = ", locked" if (meal.day, meal.slot) in locked else ""
            lines.append(
                f"- {meal_name(meal.day, meal.slot)}: {recipe.title} "
                f"({meal.scale} servings, {kcal:.0f} kcal per person{note})"
            )
        if session.edits.skipped:
            skipped = sorted((ref.day, order[ref.slot], ref.slot) for ref in session.edits.skipped)
            lines.append("Skipped: " + _join(meal_name(d, s) for d, _, s in skipped) + ".")
        if session.edits.shifts:
            shifts = _join(
                f"{meal_name(s.day, s.slot)} {(s.factor - 1) * _HUNDRED:+.0f}%"
                for s in session.edits.shifts
            )
            lines.append(f"Energy shifted: {shifts}.")
        if result.plan is not None:
            totals = result.plan.totals
            lines.append(
                f"Average day: {totals.kcal:.0f} kcal, {totals.protein_g:.0f} g protein, "
                f"{totals.fat_g:.0f} g fat, {totals.carb_g:.0f} g carbohydrate."
            )
        for item in session.pending:
            lines.append(f"Waiting for the dietitian: {item.summary}.")
        return "\n".join(lines)

    def resolve(
        self, session: RevisionSession, pending_id: str, *, confirm: bool, plan: PlanFn
    ) -> ToolOutcome | None:
        """Apply or drop a pending loosening, on the dietitian's click only.

        Returns ``None`` when no pending confirmation has this id.
        """
        pending = next((item for item in session.pending if item.id == pending_id), None)
        if pending is None:
            return None
        session.pending.remove(pending)
        action = Relax(restriction=pending.restriction, target=pending.target, diet=pending.diet)
        if not confirm:
            session.changes.append(f"Not changed, at the dietitian's decision: {pending.summary}.")
            return _outcome(action, "unchanged", f"Declined: {pending.summary}. Nothing changed.")
        profile = session.profile
        if pending.restriction == "allergen":
            profile = _with(profile, allergens=profile.allergens - {pending.target})
        elif pending.restriction == "exclusion":
            profile = _with(profile, exclusions=profile.exclusions - {pending.target})
        else:
            profile = _with(profile, diet=pending.diet)
        version = self._replan(
            session, profile, session.edits, f"Confirmed: {pending.summary}.", plan
        )
        session.changes.append(f"{pending.summary}, confirmed by the dietitian.")
        return _outcome(
            action,
            "applied",
            f"Confirmed: {pending.summary}. The week was checked again.",
            _status_facts(version),
            version.number,
        )

    # --- Tightening ---------------------------------------------------------------------

    def _exclude(self, session: RevisionSession, action: AddExclusion, plan: PlanFn) -> ToolOutcome:
        names: set[str] = set()
        for part in _parts(action.food):
            names |= self._builder.exclusions_for(part)
        new = frozenset(names) - session.profile.exclusions
        if not new:
            return _outcome(action, "unchanged", f"{_join(sorted(names))} is already excluded.")
        profile = _with(session.profile, exclusions=session.profile.exclusions | new)
        return self._tighten(session, action, profile, f"Excluded {_join(sorted(new))}.", plan)

    def _set_diet(self, session: RevisionSession, action: SetDiet, plan: PlanFn) -> ToolOutcome:
        current = session.profile.diet
        label = DIET_LABELS[action.diet]
        if action.diet == current:
            return _outcome(action, "unchanged", f"The diet is already {label.lower()}.")
        stricter = current == self._settings.intake.default_diet or current in (
            self._kg.diets_in_force(action.diet)
        )
        if not stricter:
            return _outcome(
                action,
                "refused",
                f"{label} does not include every rule of the "
                f"{DIET_LABELS[current].lower()} diet, so it would loosen the plan. A looser diet "
                "needs relax and the dietitian's confirmation; extra foods to avoid need "
                "add_exclusion.",
            )
        profile = _with(session.profile, diet=action.diet)
        return self._tighten(
            session, action, profile, f"Changed the diet to {label.lower()}.", plan
        )

    def _tighten(
        self,
        session: RevisionSession,
        action: AddExclusion | SetDiet,
        profile: ClientProfile,
        change: str,
        plan: PlanFn,
    ) -> ToolOutcome:
        forbidden = self._checker.compile_constraints(profile)
        affected = {
            ref
            for ref, meal in session.meals.items()
            if self._checker.check(self._recipe(session, meal.recipe_id), forbidden)
        }
        edits = session.edits.model_copy(
            update={
                "fixed": tuple(m for m in session.edits.fixed if (m.day, m.slot) not in affected),
                "locked": frozenset(
                    r for r in session.edits.locked if (r.day, r.slot) not in affected
                ),
            }
        )
        unlocked = sorted(
            (r.day, r.slot) for r in session.edits.locked if (r.day, r.slot) in affected
        )
        version = self._replan(session, profile, edits, change, plan)
        session.changes.append(change)
        replaced = sorted(affected)
        message = f"{change} {len(replaced)} meal(s) re-planned"
        message += f": {_join(meal_name(d, s) for d, s in replaced)}." if replaced else "."
        if unlocked:
            message += (
                f" Unlocked {_join(meal_name(d, s) for d, s in unlocked)}: the locked recipe "
                "is no longer safe."
            )
        return _outcome(action, "applied", message, _status_facts(version), version.number)

    # --- One meal -----------------------------------------------------------------------

    def _swap(self, session: RevisionSession, action: SwapRecipe, plan: PlanFn) -> ToolOutcome:
        key = (action.day, action.slot)
        meal = session.meals.get(key)
        name = meal_name(*key)
        if meal is None:
            return _outcome(action, "refused", f"No {name} is planned.")
        before = self._title(session, meal.recipe_id)
        wish = self._wish(action) if action.request else None
        picked: tuple[PlannedMeal, ...] = ()
        if action.recipe_id is not None:
            chosen = self._recipes.get(action.recipe_id)
            if (
                chosen is None
                or action.slot not in chosen.meal_types
                or action.recipe_id in session.edits.rejected
            ):
                return _outcome(action, "refused", f"That recipe cannot be used for {name}.")
            picked = (meal.model_copy(update={"recipe_id": action.recipe_id}),)
        edits = session.edits.model_copy(
            update={
                "fixed": (
                    *(m for m in session.edits.fixed if (m.day, m.slot) != key),
                    *picked,
                ),
                "locked": session.edits.locked - {MealRef(day=action.day, slot=action.slot)},
                "rejected": session.edits.rejected | {base_recipe(meal.recipe_id)},
                "wishes": (wish,) if wish is not None else (),
            }
        )
        version = self._replan(session, session.profile, edits, f"Swapped {name}.", plan)
        new = session.meals.get(key)
        if new is None:
            return _outcome(
                action,
                "applied",
                f"{name} could not be re-planned.",
                _status_facts(version),
                version.number,
            )
        after = self._title(session, new.recipe_id)
        message = f"Swapped {name}: {before} for {after}."
        if action.recipe_id is not None and base_recipe(new.recipe_id) != action.recipe_id:
            message += " The chosen recipe did not fit the week, so the best-ranked one is used."
        if wish is not None and not self._matches(session, new.recipe_id, wish):
            message += (
                f" No safe recipe matched '{action.request}', so the best-ranked one is used."
            )
        session.changes.append(
            f"{name}: {after} instead of {before}"
            + (f" ({action.request})." if action.request else ".")
        )
        facts = list(_status_facts(version))
        threshold = self._settings.agent.pattern_rejections
        pattern = threshold and rejection_pattern(
            sorted(edits.rejected),
            proteins=lambda recipe_id: (
                main_protein(self._recipes[recipe_id], self._table)
                if recipe_id in self._recipes
                else None
            ),
            kg=self._kg,
            threshold=threshold,
            forbidden=self._checker.compile_constraints(session.profile).entries.keys(),
            asked=session.asked,
        )
        if pattern:
            session.pattern = pattern
            session.asked.add(pattern.food)
            facts.append(
                f"[PATTERN] {pattern.question} Ask the dietitian; do not exclude it unasked."
            )
        return _outcome(action, "applied", message, tuple(facts), version.number)

    def _remove(
        self, session: RevisionSession, action: RemoveIngredient, plan: PlanFn
    ) -> ToolOutcome:
        key = (action.day, action.slot)
        meal = session.meals.get(key)
        name = meal_name(*key)
        if meal is None:
            return _outcome(action, "refused", f"No {name} is planned.")
        target = self._kg.resolve(action.ingredient)
        if target is None:
            return _outcome(
                action, "refused", f"NutriCart does not know the ingredient '{action.ingredient}'."
            )
        family = self._checker.members(target)
        recipe = self._recipe(session, meal.recipe_id)
        label = normalize_name(self._kg.label(NodeKind.INGREDIENT, target))
        if not any(line.kg_id in family for line in recipe.ingredients):
            return _outcome(action, "unchanged", f"{recipe.title} has no {label}.")
        forbidden = self._checker.compile_constraints(session.profile)
        lines: list[IngredientLine] = []
        notes: list[str] = []
        for line in recipe.ingredients:
            if line.kg_id not in family:
                lines.append(line)
            elif (sub := self._substitute(line, family, forbidden, recipe)) is not None:
                lines.append(sub)
                notes.append(f"{sub.name} for {line.name}")
            else:
                notes.append(f"no {line.name}")
        if not lines:
            return _outcome(action, "refused", f"{recipe.title} would have no ingredients left.")
        variant = recipe.model_copy(
            update={
                "id": f"{base_recipe(recipe.id)}{VARIANT_SEPARATOR}v{session.next_number()}",
                "title": f"{recipe.title} ({', '.join(notes)})"[:200],
                "ingredients": tuple(lines),
            }
        )
        fixed = tuple(
            m.model_copy(update={"recipe_id": variant.id}) if (m.day, m.slot) == key else m
            for m in session.edits.fixed
        )
        edits = session.edits.model_copy(
            update={"fixed": fixed, "variants": (*session.edits.variants, variant)}
        )
        change = f"{name}: {recipe.title} made with {', '.join(notes)}."
        version = self._replan(session, session.profile, edits, change, plan)
        session.changes.append(change)
        return _outcome(action, "applied", change, _status_facts(version), version.number)

    def _lock(self, session: RevisionSession, action: LockRecipe) -> ToolOutcome:
        key = (action.day, action.slot)
        meal = session.meals.get(key)
        name = meal_name(*key)
        if meal is None:
            return _outcome(action, "refused", f"No {name} is planned.")
        ref = MealRef(day=action.day, slot=action.slot)
        title = self._title(session, meal.recipe_id)
        if ref in session.edits.locked:
            return _outcome(action, "unchanged", f"{name} is already locked: {title}.")
        session.edits = session.edits.model_copy(update={"locked": session.edits.locked | {ref}})
        session.changes.append(f"Kept {name}: {title}.")
        return _outcome(
            action,
            "applied",
            f"Locked {name}: {title} stays through later changes, unless it becomes unsafe.",
        )

    def _skip(self, session: RevisionSession, action: SkipMeal, plan: PlanFn) -> ToolOutcome:
        refs = sorted(
            key
            for key in session.meals
            if key[0] == action.day and (action.slot is None or key[1] == action.slot)
        )
        what = meal_name(action.day, action.slot) if action.slot else DAY_NAMES[action.day - 1]
        if not refs:
            return _outcome(action, "refused", f"Nothing is planned on {what}.")
        skipped = frozenset(MealRef(day=day, slot=slot) for day, slot in refs)
        edits = session.edits.model_copy(
            update={
                "fixed": tuple(m for m in session.edits.fixed if (m.day, m.slot) not in refs),
                "locked": session.edits.locked - skipped,
                "skipped": session.edits.skipped | skipped,
            }
        )
        change = f"Skipped {_join(meal_name(d, s) for d, s in refs)}."
        version = self._replan(session, session.profile, edits, change, plan)
        session.changes.append(change)
        return _outcome(action, "applied", change, _status_facts(version), version.number)

    # --- Energy ---------------------------------------------------------------------------

    def _set_energy(self, session: RevisionSession, action: SetEnergy, plan: PlanFn) -> ToolOutcome:
        agent = self._settings.agent
        step = Decimal(str(agent.energy_step_pct)) / _HUNDRED
        bound = Decimal(str(agent.max_energy_shift_pct)) / _HUNDRED
        shares = energy_shares(session.profile, self._settings.nutrition)
        factors = {(s.day, s.slot): s.factor for s in session.edits.shifts}
        meals = sorted(session.meals)
        if action.direction == "balance":
            bumped, sign = self._balance(session, factors, shares, step, bound)
            if not bumped:
                return _outcome(
                    action, "unchanged", "No energy difference of at least half a step is left."
                )
            names = _join(meal_name(day, slot) for day, slot in bumped)
            what = f"Spread the difference: made {names} {'bigger' if sign > 0 else 'lighter'}"
        else:
            targets = [
                (day, slot)
                for day, slot in meals
                if (action.day is None or day == action.day)
                and (action.slot is None or slot == action.slot)
            ]
            if not targets:
                return _outcome(action, "refused", "No planned meal matches that day and meal.")
            sign = -1 if action.direction == "lower" else 1
            for key in targets:
                factors[key] = _clamp(factors.get(key, Decimal(1)) * (1 + sign * step), bound)
            scope = (
                meal_name(action.day, action.slot)
                if action.day and action.slot
                else DAY_NAMES[action.day - 1]
                if action.day
                else f"every {action.slot}"
            )
            what = f"Made {scope} {'lighter' if sign < 0 else 'bigger'}"
        shifts = tuple(
            EnergyShift(day=day, slot=slot, factor=value)
            for (day, slot), value in sorted(factors.items())
            if value != 1
        )
        edits = session.edits.model_copy(update={"shifts": shifts})
        version = self._replan(session, session.profile, edits, f"{what}.", plan)
        session.changes.append(f"{what}.")
        facts = (*_status_facts(version), *self._energy_facts(session, version))
        return _outcome(action, "applied", f"{what}.", facts, version.number)

    def _balance(
        self,
        session: RevisionSession,
        factors: dict[tuple[int, MealType], Decimal],
        shares: Mapping[MealType, Decimal],
        step: Decimal,
        bound: Decimal,
    ) -> tuple[list[tuple[int, MealType]], int]:
        """Move the energy shifted meals took out, or added, onto unshifted ones, a step each.

        Portions change in quarter servings, so spreading a difference thinly would change
        nothing. Whole steps go instead to the unshifted meals with the most room, the ones
        furthest below their target when the week must grow, until less than half a step
        of the difference is left. Returns the meals moved and the direction, 1 or -1.
        """
        moved = sum(
            (shares[slot] * (factor - 1) for (_, slot), factor in factors.items()), Decimal(0)
        )
        sign = 1 if moved < 0 else -1
        kcal = Decimal(session.profile.kcal_per_day)
        room: list[tuple[Decimal, tuple[int, MealType]]] = []
        for key, meal in sorted(session.meals.items()):
            if key in factors:
                continue
            energy = recipe_per_serving(self._recipe(session, meal.recipe_id), self._table).kcal
            target = kcal * shares[meal.slot]
            room.append((sign * (energy * meal.scale - target) / target, key))
        remaining = abs(moved)
        bumped: list[tuple[int, MealType]] = []
        for _, key in sorted(room):
            bump = shares[key[1]] * step
            if remaining < bump / 2:
                break
            factors[key] = _clamp(1 + sign * step, bound)
            remaining -= bump
            bumped.append(key)
        return bumped, sign

    def _energy_facts(self, session: RevisionSession, version: PlanVersion) -> tuple[str, ...]:
        plan = version.result.plan
        if plan is None or not plan.days:
            return ()
        shares = energy_shares(session.profile, self._settings.nutrition)
        kcal = Decimal(session.profile.kcal_per_day)
        unshifted = sum((kcal * shares[meal.slot] for meal in plan.slots), Decimal(0))
        planned = sum((day.totals.kcal for day in plan.days), Decimal(0))
        change = ((planned - unshifted) / unshifted * _HUNDRED).quantize(_GRAM, ROUND_HALF_EVEN)
        days = "; ".join(
            f"{DAY_NAMES[day.day - 1]} {day.totals.kcal:.0f} of {day.target_kcal:.0f} kcal"
            for day in plan.days
        )
        return (
            _fact(f"[E1] Planned energy by day against each day's target: {days}."),
            _fact(
                f"[E2] Over the week the plan gives {planned:.0f} kcal against the "
                f"{unshifted:.0f} kcal the profile's daily target implies ({change:+}%)."
            ),
        )

    # --- Explanations ---------------------------------------------------------------------

    def _explain(self, session: RevisionSession, action: Explain) -> ToolOutcome:
        profile = session.profile
        facts = [_fact(f"[P] {self._profile_summary(profile)}")]
        if action.day is not None and action.slot is not None:
            meal = session.meals.get((action.day, action.slot))
            name = meal_name(action.day, action.slot)
            if meal is None:
                return _outcome(action, "refused", f"No {name} is planned.")
            facts += self._meal_facts(session, meal.recipe_id, action.slot, meal.scale, name)
            if action.food is not None:
                facts.append(self._food_in_recipe(session, meal.recipe_id, action.food))
        else:
            facts += self._plan_facts(session)
            if action.food is not None:
                facts.append(self._food_in_plan(session, action.food))
        return _outcome(action, "explained", "Plan facts gathered.", tuple(facts))

    def _meal_facts(
        self, session: RevisionSession, recipe_id: str, slot: MealType, scale: Decimal, name: str
    ) -> list[str]:
        recipe = self._recipe(session, recipe_id)
        nutrients = recipe_per_serving(recipe, self._table)
        facts = [
            _fact(
                f"[R] {name} is {recipe.title}: {scale} servings per person, "
                f"{nutrients.kcal * scale:.0f} kcal and {nutrients.protein_g * scale:.0f} g "
                "protein per person."
            )
        ]
        ranked = self._ranking(session.profile, slot, session.edits.rejected)
        base = base_recipe(recipe_id)
        position = next((i for i, item in enumerate(ranked) if item.recipe_id == base), None)
        if position is not None:
            item = ranked[position]
            matched = _join(RECIPE_TAG_LABELS[tag].lower() for tag in sorted(item.matched))
            facts.append(
                _fact(
                    f"[K] It ranks {position + 1} of {len(ranked)} safe {slot} recipes. "
                    f"Preferences matched: {matched or 'none'}. Cross-encoder relevance "
                    f"{item.cross_encoder:.2f}, fit to the meal's nutrition target "
                    f"{item.nutrient_fit:.2f}, similarity to the slot's query {item.dense:.2f}, "
                    "each from 0 to 1."
                )
            )
        if VARIANT_SEPARATOR in recipe_id:
            facts.append(_fact(f"[S] A revision changed this recipe: {recipe.title}."))
        protein = sorted(
            (
                (
                    line_grams(line, self._table)
                    * row.per_100g.protein_g
                    / _HUNDRED
                    / recipe.servings,
                    line.name,
                )
                for line in recipe.ingredients
                if (row := self._table.get(line.kg_id or "")) is not None
            ),
            reverse=True,
        )[:3]
        facts.append(
            _fact(
                "[N] Protein per serving comes mostly from "
                + _join(f"{name_} ({grams:.0f} g)" for grams, name_ in protein)
                + "."
            )
        )
        facts.append(_fact(f"[I] Ingredients: {_join(line.name for line in recipe.ingredients)}."))
        restrictions = self._restrictions(session.profile)
        verdict = "no ingredient reaches" if not self._unsafe(session, recipe) else "a problem with"
        facts.append(
            _fact(
                f"[V] The knowledge-graph check found {verdict} "
                f"{restrictions or 'any restriction, because the profile has none'}."
            )
        )
        return facts

    def _plan_facts(self, session: RevisionSession) -> list[str]:
        result = session.current.result
        facts: list[str] = []
        if result.plan is not None:
            tags = Counter(
                tag
                for meal in result.plan.slots
                for tag in self._recipe(session, meal.recipe_id).tags
            )
            top = _join(
                f"{_TAG_LABELS.get(tag, tag)} {count}" for tag, count in tags.most_common(6)
            )
            facts.append(
                _fact(f"[T] Recipe tags across the {len(result.plan.slots)} meals: {top}.")
            )
            totals = result.plan.totals
            facts.append(
                _fact(
                    f"[N] The average day gives {totals.kcal:.0f} kcal, {totals.protein_g:.0f} g "
                    f"protein, {totals.fat_g:.0f} g fat and {totals.carb_g:.0f} g carbohydrate."
                )
            )
        rules = Counter(violation.rule for violation in result.rejected)
        if rules:
            facts.append(
                _fact(
                    "[X] The safety check rejected retrieved recipes for: "
                    + _join(f"{rule} ({count})" for rule, count in sorted(rules.items()))
                    + "."
                )
            )
        if result.shopping_list is not None:
            facts.append(
                _fact(
                    f"[L] The shopping list has {len(result.shopping_list.items)} items. "
                    "NutriCart has no prices."
                )
            )
        return facts

    def _food_in_recipe(self, session: RevisionSession, recipe_id: str, food: str) -> str:
        recipe = self._recipe(session, recipe_id)
        target = self._kg.resolve(food)
        if target is None:
            return _fact(f"[F] NutriCart does not know '{food}', so it cannot check for it.")
        family = self._checker.members(target)
        label = normalize_name(self._kg.label(NodeKind.INGREDIENT, target))
        found = [line.name for line in recipe.ingredients if line.kg_id in family]
        if found:
            return _fact(f"[F] {recipe.title} contains {label}: {_join(found)}.")
        lookalikes = [
            line.name for line in recipe.ingredients if label in line.name or line.name in label
        ]
        text = (
            f"[F] {recipe.title} has nothing that is, or is made from, {label} in the "
            "knowledge graph."
        )
        if lookalikes:
            text += f" It has {_join(lookalikes)}, which the graph keeps separate from {label}."
        return _fact(text)

    def _food_in_plan(self, session: RevisionSession, food: str) -> str:
        target = self._kg.resolve(food)
        if target is None:
            return _fact(f"[F] NutriCart does not know '{food}', so it cannot check for it.")
        family = self._checker.members(target)
        label = normalize_name(self._kg.label(NodeKind.INGREDIENT, target))
        hits = sorted(
            meal_name(day, slot)
            for (day, slot), meal in session.meals.items()
            if any(
                line.kg_id in family for line in self._recipe(session, meal.recipe_id).ingredients
            )
        )
        if not hits:
            return _fact(f"[F] No planned meal has anything that is, or is made from, {label}.")
        return _fact(f"[F] Meals with {label}: {_join(hits)}.")

    # --- Loosening ------------------------------------------------------------------------

    def _relax(self, session: RevisionSession, action: Relax) -> ToolOutcome:
        profile = session.profile
        requests: list[tuple[str, str | None, str]] = []
        if action.restriction == "allergen":
            for allergen in sorted(
                self._builder.allergens_named(action.target) & profile.allergens
            ):
                label = _ALLERGEN_LABELS[allergen].lower()
                requests.append((allergen, None, f"remove the {label} allergy"))
        elif action.restriction == "exclusion":
            wanted = {normalize_name(action.target)} | {
                name
                for part in _parts(action.target)
                for name in self._builder.exclusions_for(part)
            }
            for exclusion in sorted(profile.exclusions & wanted):
                requests.append((exclusion, None, f"stop excluding {exclusion}"))
        else:
            current = profile.diet
            looser: str = (
                action.diet
                if action.diet and self._looser(current, action.diet)
                else self._looser_diet(current)
            )
            if looser != current:
                requests.append(
                    (
                        current,
                        looser,
                        f"change the diet from {DIET_LABELS[current].lower()} to "
                        f"{_DIET_LABELS[looser].lower()}",
                    )
                )
        if not requests:
            return _outcome(
                action,
                "refused",
                f"The profile has no {action.restriction} '{action.target}' to loosen.",
            )
        created: list[PendingConfirmation] = []
        for target, diet, summary in requests:
            existing = next(
                (
                    p
                    for p in session.pending
                    if (p.restriction, p.target) == (action.restriction, target)
                ),
                None,
            )
            if existing is None:
                existing = PendingConfirmation(
                    id=f"p{session.next_number()}",
                    restriction=action.restriction,
                    target=target,
                    diet=diet,  # type: ignore[arg-type]
                    summary=summary[0].upper() + summary[1:],
                )
                session.pending.append(existing)
                session.approved = False
            created.append(existing)
        return _outcome(
            action,
            "pending",
            "Waiting for the dietitian to confirm on a card in the app: "
            + _join(item.summary.lower() for item in created)
            + ". Nothing has changed yet. Reply to say so.",
        )

    def _looser(self, current: str, candidate: str) -> bool:
        return candidate != current and (
            candidate == self._settings.intake.default_diet
            or candidate in self._kg.diets_in_force(current)
        )

    # --- Helpers ----------------------------------------------------------------------------

    def _replan(
        self,
        session: RevisionSession,
        profile: ClientProfile,
        edits: PlanEdits,
        cause: str,
        plan: PlanFn,
    ) -> PlanVersion:
        return session.add_version(plan(profile, edits), cause, edits)

    def _recipe(self, session: RevisionSession, recipe_id: str) -> Recipe:
        variants = {variant.id: variant for variant in session.edits.variants}
        return variants.get(recipe_id) or self._recipes[recipe_id]

    def _title(self, session: RevisionSession, recipe_id: str) -> str:
        return self._recipe(session, recipe_id).title

    def _unsafe(self, session: RevisionSession, recipe: Recipe) -> bool:
        forbidden = self._checker.compile_constraints(session.profile)
        return bool(self._checker.check(recipe, forbidden))

    def _wish(self, action: SwapRecipe) -> MealWish | None:
        request = action.request or ""
        ingredients = {
            kg_id for words in _phrases(request) if (kg_id := self._kg.resolve(words)) is not None
        }
        tags = tags_in(request)
        if not ingredients and not tags:
            return None
        return MealWish(
            day=action.day, slot=action.slot, tags=tags, ingredients=frozenset(ingredients)
        )

    def _matches(self, session: RevisionSession, recipe_id: str, wish: MealWish) -> bool:
        recipe = self._recipe(session, recipe_id)
        family = {m for kg_id in wish.ingredients for m in self._checker.members(kg_id)}
        return bool(wish.tags & recipe.tags) or any(
            line.kg_id in family for line in recipe.ingredients
        )

    def _substitute(
        self,
        line: IngredientLine,
        family: frozenset[str],
        forbidden: ForbiddenSet,
        recipe: Recipe,
    ) -> IngredientLine | None:
        """The safe sibling closest in nutrients per 100 g, in the same weight, if any."""
        if line.kg_id is None or (row := self._table.get(line.kg_id)) is None:
            return None
        grams = line_grams(line, self._table).quantize(_GRAM, ROUND_HALF_EVEN)
        ranked = sorted(
            (_distance(row, self._table[sibling]), sibling)
            for sibling in self._kg.siblings(line.kg_id)
            if sibling not in family and sibling in self._table
        )
        for _, sibling in ranked:
            name = normalize_name(self._kg.label(NodeKind.INGREDIENT, sibling))
            candidate = IngredientLine(
                raw=f"{grams} g {name}", name=name, quantity=grams, unit="g", kg_id=sibling
            )
            trial = recipe.model_copy(update={"ingredients": (candidate,)})
            if not self._checker.check(trial, forbidden):
                return candidate
        return None

    def _restrictions(self, profile: ClientProfile) -> str:
        parts = [f"{ALLERGEN_LABELS[a].lower()} allergy" for a in sorted(profile.allergens)]
        if profile.diet != self._settings.intake.default_diet:
            parts.append(f"the {DIET_LABELS[profile.diet].lower()} diet")
        parts += [f"no {e}" for e in sorted(profile.exclusions)]
        return _join(parts)

    def _profile_summary(self, profile: ClientProfile) -> str:
        preferences = _join(RECIPE_TAG_LABELS[t].lower() for t in sorted(profile.preferences))
        return (
            f"Profile: {profile.kcal_per_day} kcal a day per person, "
            f"{DIET_LABELS[profile.diet].lower()} diet; restrictions: "
            f"{self._restrictions(profile) or 'none'}; preferences: {preferences or 'none'}."
        )


def _outcome(
    action: PlanAction,
    status: ToolStatus,
    message: str,
    facts: Iterable[str] = (),
    version: int | None = None,
) -> ToolOutcome:
    return ToolOutcome(
        action=action, status=status, message=message[:1000], facts=tuple(facts), version=version
    )


def _status_facts(version: PlanVersion) -> tuple[str, ...]:
    result = version.result
    if result.status == "ok":
        return (f"[W] Version {version.number} passed every safety and nutrition check.",)
    reason = result.clarification or "; ".join(result.details) or result.status
    return (_fact(f"[W] Version {version.number} is {result.status}: {reason}"),)


def _with(profile: ClientProfile, **changes: object) -> ClientProfile:
    """The profile with ``changes``, validated again."""
    try:
        return ClientProfile.model_validate(profile.model_dump() | changes)
    except ValidationError as exc:  # pragma: no cover - every caller passes valid values
        raise ValueError(str(exc)) from None


def _clamp(factor: Decimal, bound: Decimal) -> Decimal:
    return min(max(factor, 1 - bound), 1 + bound).quantize(_STEP, ROUND_HALF_EVEN)


def _distance(first: IngredientNutrition, second: IngredientNutrition) -> Decimal:
    total = Decimal(0)
    for name in _NUTRIENTS:
        a, b = getattr(first.per_100g, name), getattr(second.per_100g, name)
        total += abs(a - b) / max(a, b, Decimal(1))
    return total


def _parts(text: str) -> list[str]:
    parts = [text]
    for separator in _LIST_SEPARATORS:
        parts = [piece.strip() for part in parts for piece in part.split(separator)]
    return [part for part in parts if part]


def _phrases(text: str) -> list[str]:
    """Every run of one to three words, longest first, to find foods a request names."""
    words = normalize_name(text).replace(",", " ").split()
    runs = [" ".join(words[i : i + n]) for n in (3, 2, 1) for i in range(len(words) - n + 1)]
    return list(dict.fromkeys(runs))


def _join(items: Iterable[str]) -> str:
    listed = list(items)
    if len(listed) <= 1:
        return "".join(listed)
    return f"{', '.join(listed[:-1])} and {listed[-1]}"


def _fact(text: str) -> str:
    return text if len(text) <= _FACT else f"{text[: _FACT - 1]}…"
