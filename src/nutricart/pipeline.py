# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""From an intake note to one :class:`PlanResult`, with every outcome a status, not a crash.

The steps run in order: parse, plan, shopping list, store matching. Each expected failure
becomes the status the system design names for it:

* a note that cannot be read, or that leaves questions open: ``needs_clarification``, until
  ``intake.max_clarification_rounds`` answers have not settled it, then ``error``;
* too few safe recipes, or a week outside the nutrition tolerance: ``infeasible``;
* a final safety re-check that finds a forbidden ingredient: ``error``, with no plan to use;
* an external service that fails after its retries: ``error`` with that service's code;
* a store that cannot be reached: ``ok`` without store matches, plus a warning, because the
  store is not a safety step and the list can still be downloaded.

The planner repairs a week before it reaches here, so a deviation still beyond tolerance
makes the result ``infeasible``: nothing outside the targets is ever called ``ok``. A revised
week runs the same way, with the revision's edits passed to the planner. The one exception is
ablation A4 (``eval.verifier`` off), which only an evaluation run may configure.
"""

from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Final, Protocol

from nutricart.config import Settings
from nutricart.domain.errors import (
    ConfigError,
    ConstraintConflict,
    ErrorCode,
    ExternalServiceError,
    InfeasiblePlan,
    NutriCartError,
    ParseError,
)
from nutricart.domain.models import (
    ClarifyingAnswer,
    ClientProfile,
    CommerceResult,
    Deviation,
    IngredientNutrition,
    MealProposal,
    PlanEdits,
    PlanResult,
    Recipe,
    ShoppingList,
)
from nutricart.shopping.builder import build_shopping_list

StepScope = Callable[[str], AbstractContextManager[object]]

_UNSAFE: Final = (
    "The final safety check found a forbidden ingredient in the chosen week, so no plan is "
    "offered. This is a defect; quote the trace id when reporting it."
)
_OFF_TARGET: Final = "The safe recipes available cannot meet the nutrition targets this week."
_NO_FIXTURE: Final = (
    "Offline mode has no store products for this list, so it has no store matches. "
    "The list is ready to download."
)
_STORE_DOWN: Final = (
    "Store matching is unavailable right now, so the list has no store products. "
    "It is ready to download."
)
_LOW_ENERGY: Final = (
    "The target of {kcal} kcal a day is below {low} kcal. Diets this low usually need medical "
    "supervision, so check that the target is intended before using the plan."
)
_LARGE_PORTION: Final = (
    "{count} meal(s) are portions above {usual} servings, because the planned meals carry the "
    "client's whole day. Check that the portions are realistic; they are flagged for review."
)
_TOO_MANY_ROUNDS: Final = (
    "The note still lacks what the plan needs after {rounds} answers. Edit the note itself "
    "and plan again."
)
_STORE_OFF: Final = "Store matching is turned off, so the list has no store products."
_NOT_CONFIGURED: Final = "Store matching needs these settings, so the list has no store products:"
_NUTRIENT_NAMES: Final = {
    "kcal": "energy",
    "protein_g": "protein",
    "fat_g": "fat",
    "carb_g": "carbohydrate",
}
_UNITS: Final = {"kcal": "kcal", "protein_g": "g", "fat_g": "g", "carb_g": "g"}


class Proposer(Protocol):
    """Proposes a week for a profile, as :class:`nutricart.planner.propose.Planner` does."""

    def propose(self, profile: ClientProfile, edits: PlanEdits | None = None) -> MealProposal:
        """Return a checked week, revised by ``edits`` when given, or raise the planner's errors."""
        ...


class Matcher(Protocol):
    """Matches a list to a store, as :class:`nutricart.shopping.match.ProductMatcher` does."""

    def match(
        self, shopping_list: ShoppingList, *, reuse: CommerceResult | None = None
    ) -> CommerceResult:
        """Return one match per item, reusing ``reuse``'s for unchanged items, or raise."""
        ...


def _no_scope(_: str) -> AbstractContextManager[object]:
    return nullcontext()


class Pipeline:
    """Runs one planning request end to end."""

    def __init__(
        self,
        *,
        parse: Callable[[str, Sequence[ClarifyingAnswer]], ClientProfile],
        planner: Proposer,
        recipes: Mapping[str, Recipe],
        table: Mapping[str, IngredientNutrition],
        name_of: Callable[[str], str],
        matcher: Matcher | None,
        settings: Settings,
        step: StepScope = _no_scope,
    ) -> None:
        """Create the pipeline.

        Args:
            parse: Turns a note into a profile, raising the parser's errors.
            planner: Proposes a week for a profile.
            recipes: Every recipe, by id.
            table: The nutrient table, for gram weights on the list.
            name_of: The display name of a knowledge-graph ingredient.
            matcher: Matches the list to a store, or ``None`` when store matching is off.
            settings: Shopping settings.
            step: Opens a scope around each step, such as a trace span.
        """
        self._parse = parse
        self._planner = planner
        self._recipes = recipes
        self._table = table
        self._name_of = name_of
        self._matcher = matcher
        self._settings = settings
        self._step = step

    def run(
        self, note: str, *, trace_id: str, answers: Sequence[ClarifyingAnswer] = ()
    ) -> PlanResult:
        """Plan for a note and the dietitian's answers to questions asked about it.

        Raises:
            InvalidInput: The note is empty or too large; the caller must fix the request.
        """
        try:
            profile = self._parse(note, answers)
        except ParseError as exc:
            rounds = self._settings.intake.max_clarification_rounds
            if len(answers) >= rounds:
                # Questions stop after a bounded number of answers, so a conversation that is
                # not converging ends with an instruction to edit the note (ADR-054).
                return PlanResult(
                    status="error",
                    trace_id=trace_id,
                    details=(_TOO_MANY_ROUNDS.format(rounds=rounds), *_messages(exc)),
                    error_code=exc.code,
                )
            return PlanResult(
                status="needs_clarification",
                trace_id=trace_id,
                clarification=exc.message,
                details=_messages(exc),
            )
        except ExternalServiceError as exc:
            return _failed(exc, trace_id)
        return self.run_for(profile, trace_id=trace_id)

    def run_for(
        self,
        profile: ClientProfile,
        *,
        trace_id: str,
        edits: PlanEdits | None = None,
        reuse: CommerceResult | None = None,
        matcher: Matcher | None = None,
    ) -> PlanResult:
        """Plan for a profile that is already parsed, or re-plan a revised week.

        ``reuse`` is the previous version's store matches: an item that has not changed keeps
        its match instead of searching the store again.
        """
        try:
            proposal = self._planner.propose(profile, edits)
        except ConstraintConflict as exc:
            return PlanResult(
                status="needs_clarification",
                trace_id=trace_id,
                profile=profile,
                clarification=exc.message,
                details=profile.ambiguities or _messages(exc),
            )
        except InfeasiblePlan as exc:
            return PlanResult(
                status="infeasible",
                trace_id=trace_id,
                profile=profile,
                details=(exc.message, *_messages(exc)),
                error_code=exc.code,
            )
        if proposal.violations:
            return PlanResult(
                status="error",
                trace_id=trace_id,
                profile=profile,
                rejected=proposal.rejected,
                violations=proposal.violations,
                details=(_UNSAFE,),
                error_code=ErrorCode.INTERNAL_ERROR,
            )
        if proposal.plan.deviations and self._settings.eval.verifier:
            return PlanResult(
                status="infeasible",
                trace_id=trace_id,
                profile=profile,
                plan=proposal.plan,
                rejected=proposal.rejected,
                details=(_OFF_TARGET, *(_describe(d) for d in proposal.plan.deviations)),
                error_code=ErrorCode.INFEASIBLE_PLAN,
            )
        recipes = {**self._recipes, **{v.id: v for v in edits.variants}} if edits else self._recipes
        with self._step("list"):
            shopping_list = build_shopping_list(
                proposal.plan,
                servings=profile.servings,
                recipes=recipes,
                table=self._table,
                name_of=self._name_of,
                settings=self._settings.shopping,
            )
        commerce, warnings = self._match(shopping_list, reuse, matcher=matcher)
        low = self._settings.nutrition.low_energy_kcal
        if profile.kcal_per_day < low:
            warnings = (_LOW_ENERGY.format(kcal=profile.kcal_per_day, low=low), *warnings)
        usual = Decimal(str(self._settings.planning.scale_max))
        if large := sum(meal.scale > usual for meal in proposal.plan.slots):
            warnings = (_LARGE_PORTION.format(count=large, usual=usual.normalize()), *warnings)
        return PlanResult(
            status="ok",
            trace_id=trace_id,
            profile=profile,
            plan=proposal.plan,
            shopping_list=shopping_list,
            commerce=commerce,
            rejected=proposal.rejected,
            warnings=warnings,
        )

    def _match(
        self,
        shopping_list: ShoppingList,
        reuse: CommerceResult | None,
        *,
        matcher: Matcher | None = None,
    ) -> tuple[CommerceResult | None, tuple[str, ...]]:
        selected = matcher or self._matcher
        if selected is None:
            return None, (_STORE_OFF,)
        try:
            with self._step("commerce"):
                return selected.match(shopping_list, reuse=reuse), ()
        except ExternalServiceError as exc:
            return None, (_NO_FIXTURE if exc.code is ErrorCode.CACHE_MISS else _STORE_DOWN,)
        except ConfigError as exc:
            return None, (f"{_NOT_CONFIGURED} {', '.join(sorted(exc.errors))}.",)


def _failed(exc: ExternalServiceError, trace_id: str) -> PlanResult:
    return PlanResult(
        status="error", trace_id=trace_id, details=(exc.message,), error_code=exc.code
    )


def _messages(exc: NutriCartError) -> tuple[str, ...]:
    return tuple(message for messages in exc.errors.values() for message in messages)


def _describe(deviation: Deviation) -> str:
    unit = _UNITS[deviation.nutrient]
    change = (
        (deviation.actual - deviation.target) / deviation.target * 100
        if deviation.target
        else Decimal(0)
    )
    percent = change.quantize(Decimal(1), rounding=ROUND_HALF_EVEN)
    return (
        f"{deviation.scope.capitalize()}: {_NUTRIENT_NAMES[deviation.nutrient]} "
        f"{deviation.actual} {unit} against a target of {deviation.target} {unit} "
        f"({percent:+}%)."
    )
