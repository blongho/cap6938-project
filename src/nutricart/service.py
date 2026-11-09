# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The application service: the single entry point every interface calls.

The CLI, API, UI and evaluation harness hold no business logic. Each one adapts its input
to a call on this class and its result to its own output format.
"""

import logging
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.trace import Span, Status, StatusCode, Tracer, format_trace_id
from pydantic import JsonValue

from nutricart.adapters.cart.kroger import create as create_kroger_cart
from nutricart.adapters.cart.offline import OfflineCart
from nutricart.agent.attention import review_flags
from nutricart.agent.loop import RevisionAgent
from nutricart.agent.session import RevisionSession, SessionStore, meal_name, note_with_changes
from nutricart.agent.tools import PlanFn, Toolbox
from nutricart.baselines.single_prompt import SinglePromptBaseline, as_recipes
from nutricart.benchmark import load_conversations, load_notes
from nutricart.config import Settings
from nutricart.domain.errors import (
    ConfigError,
    ErrorCode,
    ExternalServiceError,
    InvalidInput,
    NotFound,
    NutriCartError,
    ParseError,
)
from nutricart.domain.models import (
    AddExclusion,
    BaselineComparison,
    BaselineMealCheck,
    BaselineRun,
    BenchmarkNote,
    CartLine,
    CartReceipt,
    ClarifyingAnswer,
    ClientProfile,
    ConversationTurn,
    DemoScenario,
    Explanation,
    IngredientNutrition,
    LockRecipe,
    MealProposal,
    MealRef,
    MealType,
    NutrientTotals,
    PlanAction,
    PlanEdits,
    PlanResult,
    PurchaseLine,
    PurchaseSummary,
    RankedRecipe,
    Readiness,
    ReadinessCheck,
    Recipe,
    RemoveIngredient,
    SessionView,
    SwapRecipe,
    TurnResult,
)
from nutricart.explain.rag import Explainer
from nutricart.kg.keyword import KeywordChecker
from nutricart.kg.loader import KnowledgeGraph, load_knowledge_graph, normalize_name
from nutricart.kg.reasoner import KnowledgeGraphChecker
from nutricart.middleware.commerce import ManagedCommerce
from nutricart.middleware.llm import ManagedLLM, request_key
from nutricart.middleware.stack import build_cache_store, build_fixture_store, build_invoker
from nutricart.nutrition.reference_intake import REFERENCE_INTAKES, load_reference_intakes
from nutricart.nutrition.table import NUTRITION_FILE, load_nutrition_table
from nutricart.nutrition.verifier import macro_targets_for, recipe_per_serving
from nutricart.observability import semconv
from nutricart.observability.context import current_run_id, run_scope, step_started
from nutricart.observability.redaction import Redactor
from nutricart.observability.tracing import RecentTraces, create_tracer_provider
from nutricart.parser.intake import IntakeParser, note_digest, note_with_answers
from nutricart.parser.profile import ProfileBuilder
from nutricart.pipeline import Pipeline
from nutricart.planner.propose import Planner, StepScope, base_recipe
from nutricart.ports.cart import CartAccount, CartPort
from nutricart.ports.commerce import CommercePort
from nutricart.ports.llm import LLMProvider
from nutricart.recipes.library import LIBRARY_INDEX, LIBRARY_RECIPES, load_recipes
from nutricart.registry import create_commerce, create_llm_provider
from nutricart.retrieval.dense import DenseRetriever
from nutricart.retrieval.index import RecipeIndex, load_index
from nutricart.retrieval.rerank import ProfileReranker
from nutricart.scenarios import load_scenarios
from nutricart.shopping.export import shopping_csv
from nutricart.shopping.match import ProductMatcher, choose
from nutricart.shopping.printable import printable_plan, purchase_csv
from nutricart.shopping.review import purchases, summarize_purchases

_log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class _Components:
    tracer: Tracer | None
    recent: RecentTraces | None
    kg: KnowledgeGraph
    parser: IntakeParser
    planner: Planner
    pipeline: Pipeline
    recipes: Mapping[str, Recipe]
    table: Mapping[str, IngredientNutrition]
    toolbox: Toolbox
    agent: RevisionAgent
    explainer: Explainer
    baseline: SinglePromptBaseline


class NutriCartService:
    """Use cases of the system.

    Components are built on first use rather than at construction, so a probe can report a
    missing dependency instead of the process failing to start.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        llm: LLMProvider | None = None,
        commerce: CommercePort | None = None,
        cart: CartPort | None = None,
        tracer_provider: TracerProvider | None = None,
        evaluation: bool = False,
    ) -> None:
        """Create the service from validated settings.

        Args:
            settings: Validated settings.
            llm: Replaces the configured provider, for tests. It still runs inside the
                middleware chain.
            commerce: Replaces the configured store, for tests. It still runs inside the
                middleware chain.
            cart: Replaces the store cart, for tests.
            tracer_provider: Replaces the JSONL trace writer, for tests.
            evaluation: Whether an evaluation run is the caller. Only it may switch off a
                safety or nutrition gate (ablations A2 and A4); anyone else is refused.

        Raises:
            ConfigError: An ablation that weakens a gate is configured outside evaluation.
        """
        if not evaluation and (
            settings.eval.checker != "knowledge_graph" or not settings.eval.verifier
        ):
            raise ConfigError(
                "The keyword checker and the disabled verifier are for evaluation runs only.",
                errors={"eval": ["Set eval.checker to knowledge_graph and eval.verifier to true."]},
            )
        self._settings = settings
        self._llm = llm
        self._commerce = commerce
        self._cart = cart
        self._tracer_provider = tracer_provider
        self._components: _Components | None = None
        self._lock = threading.Lock()
        self._sessions = SessionStore(settings.agent.max_sessions)
        if (fallback := settings.fallback) is not None:
            _log.warning(
                "mode.fallback",
                extra={
                    "fields": {
                        "requested": fallback.requested,
                        "mode": settings.mode,
                        "missing": list(fallback.missing),
                    }
                },
            )

    @property
    def settings(self) -> Settings:
        """The settings this service was built with."""
        return self._settings

    def parse_intake(self, note: str, answers: Sequence[ClarifyingAnswer] = ()) -> ClientProfile:
        """Parse an intake note, and any answers to NutriCart's questions, into a profile.

        Raises:
            InvalidInput: The note is empty or too large.
            ParseError: The note could not be read, or lacks a fact the plan needs.
            ExternalServiceError: The language model failed after retries and fallback.
        """
        parts = self._parts()
        with run_scope(current_run_id() or uuid.uuid4().hex), _step(parts.tracer, "parse") as span:
            if span is not None:
                span.set_attribute(semconv.NOTE_SHA256, note_digest(note))
                span.set_attribute(semconv.PROMPT_HASH, parts.parser.prompt_hash)
            return parts.parser.parse(note, answers)

    def propose(self, note: str) -> MealProposal:
        """Parse an intake note and propose a week for it.

        Raises:
            InvalidInput: The note is empty or too large.
            ParseError: The note could not be read, or lacks a fact the plan needs.
            ConstraintConflict: The note leaves questions open; ``errors`` lists them.
            InfeasiblePlan: Too few safe recipes are left for a meal slot.
            ExternalServiceError: The language model failed after retries and fallback.
        """
        with run_scope(current_run_id() or uuid.uuid4().hex):
            return self.propose_for(self.parse_intake(note))

    def propose_for(self, profile: ClientProfile) -> MealProposal:
        """Propose a week for a profile that is already parsed.

        Raises:
            ConstraintConflict: The profile carries open questions.
            InfeasiblePlan: Too few safe recipes are left for a meal slot.
        """
        parts = self._parts()
        with run_scope(current_run_id() or uuid.uuid4().hex):
            return parts.planner.propose(profile)

    def plan(self, note: str, answers: Sequence[ClarifyingAnswer] = ()) -> PlanResult:
        """Plan a week and its shopping list for an intake note.

        Every expected outcome is a status on the result: a note to clarify, an infeasible
        week, an external failure or a plan, possibly without store matches.

        Raises:
            InvalidInput: The note is empty or too large.
        """
        parts = self._parts()
        return self._run(
            parts, lambda trace_id: parts.pipeline.run(note, trace_id=trace_id, answers=answers)
        )

    def baseline(self, note: str) -> BaselineRun:
        """Run the single-prompt baseline (A0) on a note, for evaluation only.

        A reply that does not validate and a provider that fails are outcomes of the run,
        recorded as its error code, because the evaluation scores them.

        Raises:
            InvalidInput: The note is empty or too large.
        """
        parts = self._parts()
        run_id = current_run_id() or uuid.uuid4().hex
        with run_scope(run_id), _root(parts.tracer, "baseline") as span:
            trace_id = run_id if span is None else format_trace_id(span.get_span_context().trace_id)
            if span is not None:
                span.set_attribute(semconv.NOTE_SHA256, note_digest(note))
                span.set_attribute(semconv.PROMPT_HASH, parts.baseline.prompt_hash)
            try:
                return BaselineRun(trace_id=trace_id, plan=parts.baseline.plan(note))
            except (ParseError, ExternalServiceError) as exc:
                return BaselineRun(trace_id=trace_id, error_code=exc.code)

    def compare_baseline(self, note: str, profile: ClientProfile) -> BaselineComparison:
        """Ask the LLM-only baseline (A0) for the note's week, and check it against ``profile``.

        The demo shows this beside NutriCart's plan. The knowledge-graph checker judges every
        baseline meal against the profile NutriCart parsed, so the comparison shows what one
        prompt gets wrong; nothing the baseline writes reaches NutriCart's plan.

        Raises:
            InvalidInput: The note is empty or too large.
        """
        run = self.baseline(note)
        if run.plan is None:
            return BaselineComparison(trace_id=run.trace_id, error_code=run.error_code)
        if run.plan.question is not None:
            return BaselineComparison(trace_id=run.trace_id, question=run.plan.question)
        kg = self._parts().kg
        checker = KnowledgeGraphChecker(kg)
        forbidden = checker.compile_constraints(profile)
        return BaselineComparison(
            trace_id=run.trace_id,
            meals=tuple(
                BaselineMealCheck(
                    day=meal.day,
                    slot=meal.slot,
                    title=meal.title,
                    violations=checker.check(recipe, forbidden),
                )
                for meal, recipe in as_recipes(run.plan, kg.resolve)
            ),
        )

    def prompt_hashes(self) -> Mapping[str, str]:
        """The hash of each component's prompt set, for run manifests."""
        parts = self._parts()
        return {
            "intake": parts.parser.prompt_hash,
            "baseline": parts.baseline.prompt_hash,
            "agent": parts.agent.prompt_hash,
            "explain": parts.explainer.prompt_hash,
        }

    def plan_for(self, profile: ClientProfile) -> PlanResult:
        """Plan a week and its shopping list for a profile that is already parsed."""
        parts = self._parts()
        return self._run(parts, lambda trace_id: parts.pipeline.run_for(profile, trace_id=trace_id))

    def start_session(
        self, note: str, answers: Sequence[ClarifyingAnswer] = ()
    ) -> tuple[PlanResult, SessionView | None]:
        """Plan for a note and open a revision session on the result.

        ``answers`` are the dietitian's answers to the questions NutriCart asked about the
        note. They are added after the note, which stays as written, and the session keeps
        the note with its answers. A result without a profile, such as an unreadable note,
        opens no session.

        Raises:
            InvalidInput: The note, with its answers, is empty or too large.
        """
        result = self.plan(note, answers)
        if result.profile is None:
            return result, None
        record = note_with_answers(note, answers) if answers else note
        return result, self._view(self._sessions.create(record, result))

    def start_session_for(
        self, profile: ClientProfile, *, note: str | None = None
    ) -> tuple[PlanResult, SessionView]:
        """Plan for a parsed profile and open a revision session on the result."""
        result = self.plan_confirmed(profile)
        session = self._sessions.create(note, result)
        if note is not None:
            session.changes.append("Confirmed profile: " + profile.model_dump_json())
        return result, self._view(session)

    def plan_confirmed(self, profile: ClientProfile) -> PlanResult:
        """Build a candidate without consuming a session or evicting the user's active work."""
        builder = ProfileBuilder(self._parts().kg, self._settings.intake)
        exclusions = frozenset(
            name for value in profile.exclusions for name in builder.exclusions_for(value)
        )
        return self.plan_for(profile.model_copy(update={"exclusions": exclusions}))

    def activate_plan(self, result: PlanResult, *, note: str) -> SessionView:
        """Open a review session only once the UI accepts a checked, current candidate."""
        if result.status != "ok" or result.profile is None:
            raise InvalidInput("Only a checked candidate can replace the active plan.")
        session = self._sessions.create(note, result)
        session.changes.append("Confirmed profile: " + result.profile.model_dump_json())
        return self._view(session)

    def session(self, session_id: str) -> SessionView:
        """A revision session as it stands.

        Raises:
            NotFound: No such session, or it has ended.
        """
        session = self._sessions.get(session_id)
        with session.lock:
            return self._view(session)

    def revise(
        self, session_id: str, message: str, *, expected_version: int | None = None
    ) -> TurnResult:
        """Answer one revision request in words; the agent chooses the actions.

        Raises:
            NotFound: No such session, or it has ended.
            InvalidInput: The request is empty or too long.
        """
        parts = self._parts()
        session = self._sessions.get(session_id)
        with session.lock:
            self._check_version(session, expected_version)
            request = parts.agent.clean(message)
            turn = self._in_turn(
                parts, session, lambda plan: parts.agent.turn(session, request, plan)
            )
            if not turn.needs_live:
                # A request offline mode could not answer leaves no trace in the history, so
                # the recorded requests that follow still match.
                session.conversation.append(
                    ConversationTurn(message=request, reply=turn.reply, outcomes=turn.outcomes)
                )
            return TurnResult(
                session=self._view(session),
                reply=turn.reply,
                outcomes=turn.outcomes,
                asked=turn.asked,
                needs_live=turn.needs_live,
                error_code=turn.error_code,
            )

    def apply(
        self, session_id: str, action: PlanAction, *, expected_version: int | None = None
    ) -> TurnResult:
        """Run one action the dietitian chose with a button; no language model is involved.

        Raises:
            NotFound: No such session, or it has ended.
        """
        parts = self._parts()
        session = self._sessions.get(session_id)
        with session.lock:
            self._check_version(session, expected_version)
            outcome = self._in_turn(
                parts, session, lambda plan: parts.toolbox.apply(session, action, plan)
            )
            session.conversation.append(
                ConversationTurn(
                    message=f"(The dietitian used a button: {button_text(action)}.)",
                    reply=outcome.message,
                    outcomes=(outcome,),
                )
            )
            return TurnResult(
                session=self._view(session), reply=outcome.message, outcomes=(outcome,)
            )

    def resolve(
        self,
        session_id: str,
        pending_id: str,
        *,
        confirm: bool,
        expected_version: int | None = None,
    ) -> TurnResult:
        """Confirm or decline a pending loosening. Only this call can loosen a profile.

        Raises:
            NotFound: No such session or pending confirmation.
        """
        parts = self._parts()
        session = self._sessions.get(session_id)
        with session.lock:
            self._check_version(session, expected_version)
            outcome = self._in_turn(
                parts,
                session,
                lambda plan: parts.toolbox.resolve(session, pending_id, confirm=confirm, plan=plan),
            )
            if outcome is None:
                raise NotFound(errors={"pending": ["No pending confirmation has this id."]})
            verb = "confirmed" if confirm else "declined"
            session.conversation.append(
                ConversationTurn(
                    message=f"(The dietitian {verb} a loosening.)",
                    reply=outcome.message,
                    outcomes=(outcome,),
                )
            )
            return TurnResult(
                session=self._view(session), reply=outcome.message, outcomes=(outcome,)
            )

    def alternatives(self, session_id: str, day: int, slot: MealType) -> tuple[RankedRecipe, ...]:
        """Safe recipes to offer in place of one meal, best ranked first, with their signals.

        They are the planner's own ranking for the slot, without recipes already in the week or
        rejected in the session. Picking one is a :class:`SwapRecipe` with its ``recipe_id``.

        Raises:
            NotFound: No such session, or it has ended.
        """
        parts = self._parts()
        session = self._sessions.get(session_id)
        with session.lock:
            if (day, slot) not in session.meals:
                return ()
            week = {base_recipe(meal.recipe_id) for meal in session.meals.values()}
            ranked = parts.planner.ranking(session.profile, slot, session.edits.rejected)
            offered = (r for r in ranked if r.recipe_id not in week)
            return tuple(offered)[: self._settings.review.alternatives]

    def choose_product(
        self,
        session_id: str,
        item_name: str,
        product_id: str,
        *,
        expected_version: int | None = None,
    ) -> SessionView:
        """Buy one of an item's alternative products instead; this makes a new version.

        Raises:
            NotFound: No such session, or the item has no such alternative.
        """
        session = self._sessions.get(session_id)
        with session.lock:
            self._check_version(session, expected_version)
            result = session.current.result
            commerce = (
                choose(result.commerce, item_name, product_id)
                if result.commerce is not None
                else None
            )
            if commerce is None:
                raise NotFound(errors={"product": ["The item has no such alternative product."]})
            chosen = next(m for m in commerce.matches if m.item.name == item_name)
            session.add_version(
                result.model_copy(update={"commerce": commerce}),
                f"Chose {chosen.description} for {item_name}.",
                session.edits,
            )
            return self._view(session)

    def explanation_available(self, session_id: str) -> bool:
        """Whether this exact plan can be explained in the current execution mode."""
        if self._settings.mode != "offline":
            return True
        view = self.session(session_id)
        if view.current.result.status != "ok":
            return False
        parts = self._parts()
        recipes = {**parts.recipes, **{v.id: v for v in view.variants}}
        request = parts.explainer.request(view.current.result, recipes)
        provider = self._llm.name if self._llm else self._settings.llm.provider
        return (
            build_fixture_store(self._settings).get("llm.complete", request_key(provider, request))
            is not None
        )

    def baseline_available(self, note: str) -> bool:
        """Whether an offline recording exists before offering an otherwise unavailable action."""
        if self._settings.mode != "offline":
            return True
        request = self._parts().baseline.request(note)
        provider = self._llm.name if self._llm else self._settings.llm.provider
        return (
            build_fixture_store(self._settings).get("llm.complete", request_key(provider, request))
            is not None
        )

    def explain(self, session_id: str) -> Explanation:
        """Explain the current version of a passing plan, once; later calls return it again.

        The model words the explanation from the plan's own facts, and every sentence it
        cannot support from them is dropped. The plan itself never changes.

        Raises:
            NotFound: No such session, or it has ended.
            InvalidInput: The current version is not a passing plan.
            ExternalServiceError: The language model failed after retries and fallback, or
                offline mode has no recorded explanation for this plan.
        """
        parts = self._parts()
        session = self._sessions.get(session_id)
        with session.lock:
            version = session.current
            result = version.result
            if result.explanation is not None:
                return result.explanation
            if result.status != "ok":
                raise InvalidInput(
                    errors={"plan": ["Only a plan that passed every check is explained."]}
                )
            recipes = {**parts.recipes, **{r.id: r for r in session.edits.variants}}
            started = time.perf_counter()
            run_id = uuid.uuid4().hex
            with run_scope(run_id), _root(parts.tracer, "explanation") as span:
                trace_id = (
                    run_id if span is None else format_trace_id(span.get_span_context().trace_id)
                )
                if span is not None:
                    span.set_attribute(semconv.PROMPT_HASH, parts.explainer.prompt_hash)
                with _step(parts.tracer, "explain"):
                    explanation = parts.explainer.explain(result, recipes)
                self._completed(
                    "explain.completed",
                    started,
                    trace_id,
                    sentences=len(explanation.sentences),
                    dropped=len(explanation.dropped),
                )
            explained = result.model_copy(update={"explanation": explanation})
            session.versions[-1] = version.model_copy(update={"result": explained})
            return explanation

    def approve(self, session_id: str, *, expected_version: int | None = None) -> SessionView:
        """Approve the current version, which unlocks export.

        Raises:
            NotFound: No such session, or it has ended.
            InvalidInput: The current version did not pass every check.
        """
        session = self._sessions.get(session_id)
        with session.lock:
            self._check_version(session, expected_version)
            blockers = self._view(session).approval_blockers
            if blockers:
                raise InvalidInput("Review is not complete.", errors={"plan": list(blockers)})
            session.approved = True
            return self._view(session)

    def mark_reviewed(
        self, session_id: str, day: int, slot: MealType, *, expected_version: int | None = None
    ) -> SessionView:
        """Record that the dietitian opened a flagged meal.

        Raises:
            NotFound: No such session, or it has ended.
        """
        session = self._sessions.get(session_id)
        with session.lock:
            self._check_version(session, expected_version)
            if (day, slot) not in session.meals:
                raise InvalidInput("This meal is no longer in the plan.")
            session.reviewed.add(MealRef(day=day, slot=slot))
            return self._view(session)

    def note_with_changes(self, session_id: str) -> str:
        """The intake note with the session's agreed changes appended, to keep.

        Raises:
            NotFound: No such session, or it has ended.
        """
        session = self._sessions.get(session_id)
        with session.lock:
            return note_with_changes(session)

    def session_csv(self, session_id: str, *, expected_version: int | None = None) -> str:
        """The approved plan's shopping list as CSV.

        Raises:
            NotFound: No such session, or it has ended.
            InvalidInput: The plan is not approved yet.
        """
        session = self._sessions.get(session_id)
        with session.lock:
            self._check_version(session, expected_version)
            if not session.approved or self._view(session).approval_blockers:
                raise InvalidInput(
                    "Approve the plan before exporting its shopping list.",
                    errors={"plan": ["The plan is not approved."]},
                )
            return purchase_csv(self._view(session))

    def cart(self) -> CartPort:
        """The store cart: Kroger in live and cached modes, a simulation offline."""
        with self._lock:
            if self._cart is None:
                if self._settings.mode == "offline":
                    self._cart = OfflineCart()
                else:
                    self._cart = create_kroger_cart(self._settings)
            return self._cart

    def cart_authorization_url(self, state: str) -> str | None:
        """The store's sign-in page for the client's consent, or ``None`` when none is needed.

        Raises:
            ConfigError: The store's keys are not configured.
        """
        return self.cart().authorization_url(state)

    def connect_cart(self, code: str) -> CartAccount:
        """Exchange the code the store's sign-in returned for the client's consent.

        Raises:
            ExternalServiceError: The store did not accept the code.
        """
        account = self.cart().connect(code)
        _log.info("cart.connected", extra={"fields": {"provider": self.cart().name}})
        return account

    def send_to_cart(
        self, session_id: str, account: CartAccount, *, expected_version: int
    ) -> tuple[CartReceipt, CartAccount]:
        """Add the approved version's items to buy to the client's store cart.

        Only an approved version with no open review can be sent, each version once, so a
        repeated click never doubles the cart. Items already owned or without a store match
        stay on the checklist and are not sent. Nothing is purchased.

        Raises:
            NotFound: No such session, or it has ended.
            InvalidInput: The plan is not approved, has nothing to send, or was already sent.
            ExternalServiceError: The store refused or did not answer; the version is not
                marked as sent.
        """
        session = self._sessions.get(session_id)
        with session.lock:
            self._check_version(session, expected_version)
            view = self._view(session)
            if not session.approved or view.approval_blockers:
                raise InvalidInput(
                    "Approve the plan before sending its list to a store cart.",
                    errors={"plan": ["The plan is not approved."]},
                )
            number = session.current.number
            if number in session.carted:
                raise InvalidInput(
                    f"Version {number} is already in the cart. Open the cart to review it."
                )
            rows = purchases(view)
            lines = tuple(
                CartLine(product_id=row.product_id, quantity=row.packages)
                for row in rows
                if row.product_id and row.packages
            )
            if not lines:
                raise InvalidInput("No item on this list has a store product to send.")
            unmatched = sum(1 for row in rows if row.remaining > 0 and not row.product_id)
            cart = self.cart()
            renewed = cart.add(account, lines)
            session.carted.add(number)
            _log.info(
                "cart.sent",
                extra={"fields": {"provider": cart.name, "lines": len(lines), "version": number}},
            )
            receipt = CartReceipt.model_validate(
                {
                    "provider": cart.name,
                    "version": number,
                    "lines": lines,
                    "unmatched": unmatched,
                    "simulated": cart.simulated,
                    "cart_url": cart.cart_url,
                }
            )
            return receipt, renewed

    @staticmethod
    def _check_version(session: RevisionSession, expected: int | None) -> None:
        """Reject controls rendered for an older version rather than applying them elsewhere."""
        if expected is not None and expected != session.current.number:
            raise InvalidInput("The plan changed. Refresh and review the current version.")

    def unlock(
        self, session_id: str, day: int, slot: MealType, *, expected_version: int
    ) -> SessionView:
        """Remove a recipe lock without changing the meal or bypassing later safety checks."""
        session = self._sessions.get(session_id)
        with session.lock:
            self._check_version(session, expected_version)
            edits = session.edits.model_copy(
                update={"locked": session.edits.locked - {MealRef(day=day, slot=slot)}}
            )
            session.add_version(session.current.result, f"Unlocked {meal_name(day, slot)}.", edits)
            return self._view(session)

    def restore(self, session_id: str, version: int, *, expected_version: int) -> SessionView:
        """Restore checked meals under the current profile, never its old restrictions."""
        session = self._sessions.get(session_id)
        with session.lock:
            self._check_version(session, expected_version)
            target = next((v for v in session.versions if v.number == version), None)
            if target is None or target.result.plan is None:
                raise InvalidInput("This version has no meals to restore.")
            edits = target.edits.model_copy(
                update={
                    "fixed": tuple(target.result.plan.slots),
                    "variants": session.edits.variants,
                }
            )
            result = self._in_turn(
                self._parts(), session, lambda plan: plan(session.profile, edits)
            )
            if result.status != "ok":
                raise InvalidInput(
                    "Those meals cannot be restored under the current "
                    "restrictions. The current plan is unchanged."
                )
            if (
                target.result.plan == session.current.result.plan
                and target.result.profile == session.profile
            ):
                result = result.model_copy(update={"commerce": target.result.commerce})
                session.store_id = target.store_id
            session.owned = dict(target.owned)
            session.verified_products.clear()
            session.add_version(
                result,
                f"Restored meals from version {version}, checked under current restrictions.",
                edits,
            )
            session.changes.append(
                f"Restored meals from version {version}; current restrictions retained."
            )
            return self._view(session)

    def set_owned(
        self, session_id: str, item_name: str, amount: Decimal, *, expected_version: int
    ) -> SessionView:
        """Record pantry ownership in the list item's units without changing meal requirements."""
        session = self._sessions.get(session_id)
        with session.lock:
            self._check_version(session, expected_version)
            shopping = session.current.result.shopping_list
            item = (
                next((i for i in shopping.items if i.name == item_name), None) if shopping else None
            )
            if item is None or not amount.is_finite() or amount < 0 or amount > item.quantity:
                raise InvalidInput(
                    "Enter an owned quantity between zero and the amount "
                    "needed, in the displayed unit."
                )
            previous = session.owned.get(item_name, Decimal(0))
            if previous == amount:
                return self._view(session)
            session.owned[item_name] = amount
            session.add_version(
                session.current.result,
                f"{item_name}: owned {previous} → {amount} {item.unit}.",
                session.edits,
            )
            return self._view(session)

    def verify_product(
        self, session_id: str, product_id: str, *, verified: bool, expected_version: int
    ) -> SessionView:
        """Record a human label review; never claim the ingredient checker verified a product."""
        session = self._sessions.get(session_id)
        with session.lock:
            self._check_version(session, expected_version)
            commerce = session.current.result.commerce
            if commerce is None or not any(m.product_id == product_id for m in commerce.matches):
                raise InvalidInput("This product is no longer selected.")
            if verified:
                session.verified_products.add(product_id)
            else:
                session.verified_products.discard(product_id)
            session.add_version(
                session.current.result, "Updated human product-label review.", session.edits
            )
            return self._view(session)

    def purchase_lines(self, session_id: str) -> tuple[PurchaseLine, ...]:
        """The current purchase requirements, with known costs and verification state."""
        return purchases(self.session(session_id))

    def purchase_summary(self, session_id: str) -> PurchaseSummary:
        """Return purchase totals and missing-price coverage computed by the shopping layer."""
        return summarize_purchases(self.session(session_id))

    def printable(self, session_id: str, *, expected_version: int) -> str:
        """Export an approved readable plan with no intake note or store marketing content."""
        session = self._sessions.get(session_id)
        with session.lock:
            self._check_version(session, expected_version)
            if not session.approved or self._view(session).approval_blockers:
                raise InvalidInput("Approve this version before exporting it.")
            recipes = {**self.recipes, **{v.id: v for v in session.edits.variants}}
            return printable_plan(self._view(session), recipes)

    def nutrition_comparison(self, result: PlanResult) -> list[dict[str, str]]:
        """Present the verifier's targets and tolerances in consistent per-person units."""
        plan, profile = result.plan, result.profile
        if plan is None or profile is None:
            return []
        rows: list[dict[str, str]] = []

        def row(
            scope: str, nutrient: str, actual: Decimal, target: Decimal, tolerance: float
        ) -> dict[str, str]:
            fraction = Decimal(str(tolerance)) / 100
            return {
                "Scope": scope,
                "Nutrient": nutrient,
                "Actual": f"{actual:.1f}",
                "Target": f"{target:.1f}",
                "Acceptable range": f"{target * (1 - fraction):.1f} "
                "to {target * (1 + fraction):.1f}",
                "Difference": f"{actual - target:+.1f}",
            }

        for day in plan.days:
            rows.append(
                row(
                    f"Day {day.day} per person",
                    "Energy (kcal)",
                    day.totals.kcal,
                    day.target_kcal,
                    self._settings.nutrition.energy_tolerance_pct,
                )
            )
        energy = (
            sum((d.target_kcal for d in plan.days), Decimal(0)) / len(plan.days)
            if plan.days
            else Decimal(0)
        )
        targets = macro_targets_for(profile, energy)
        for name, label in (
            ("protein_g", "Protein (g)"),
            ("fat_g", "Fat (g)"),
            ("carb_g", "Carbohydrate (g)"),
        ):
            actual = getattr(plan.totals, name)
            rows.append(
                row(
                    "Average planned day per person",
                    label,
                    actual,
                    targets[name],
                    self._settings.nutrition.macro_tolerance_pct,
                )
                if name in targets
                else {
                    "Scope": "Average planned day per person",
                    "Nutrient": label,
                    "Actual": str(actual),
                    "Target": "Not set",
                    "Acceptable range": "Not set",
                    "Difference": "Not applicable",
                }
            )
        return rows

    def meal_nutrients(self, recipe: Recipe, scale: Decimal) -> NutrientTotals:
        """Use the same committed nutrient table and arithmetic as the planner."""
        table = self._parts().table
        values = recipe_per_serving(recipe, table)
        return NutrientTotals(
            **{name: value * scale for name, value in values.model_dump().items()}
        )

    def select_store(
        self, session_id: str, location_id: str, *, expected_version: int
    ) -> SessionView:
        """Rematch only this session at an explicit location; preserve the plan on failure."""
        session = self._sessions.get(session_id)
        with session.lock:
            self._check_version(session, expected_version)
            shopping = session.current.result.shopping_list
            if shopping is None:
                raise InvalidInput("Generate a checked shopping list first.")
            if (
                self._settings.mode == "offline"
                and location_id != self._settings.commerce.location_id
            ):
                raise InvalidInput(
                    "Offline mode supports only the configured Demo Market recording."
                )
            if location_id and (not location_id.isdigit() or len(location_id) > 32):
                raise InvalidInput("Enter the numeric store location ID.")
            matcher = self._matcher(self._parts().tracer, location_id=location_id)
            if matcher is None:
                raise InvalidInput("Store matching is not configured.")
            commerce = matcher.match(shopping)
            session.store_id = location_id
            session.verified_products.clear()
            result = session.current.result.model_copy(update={"commerce": commerce})
            session.add_version(
                result,
                f"Selected store {location_id or 'default'}; prices refreshed.",
                session.edits,
            )
            return self._view(session)

    def suggestions(self, note: str) -> tuple[str, ...]:
        """The scripted requests of the demo scenario for this note, offered as chips.

        Only the demo's scripts are recorded for offline mode, so only they are offered.
        """
        data_dir = self._settings.resolve(self._settings.paths.data_dir)
        scripts = {
            scenario.conversation
            for scenario in load_scenarios(data_dir)
            if scenario.note == note and scenario.conversation is not None
        }
        return tuple(
            turn.say
            for conversation in load_conversations(data_dir)
            if conversation.id in scripts
            for turn in conversation.turns
            if turn.say is not None
        )

    def scenarios(self) -> tuple[DemoScenario, ...]:
        """The demo's scripted scenarios, in presentation order."""
        return load_scenarios(self._settings.resolve(self._settings.paths.data_dir))

    def _view(self, session: RevisionSession) -> SessionView:
        recipes = {**self._parts().recipes, **{v.id: v for v in session.edits.variants}}
        flags = review_flags(session.current.result, recipes, self._settings, session.reviewed)
        return session.view(flags)

    def _in_turn[T](
        self, parts: _Components, session: RevisionSession, work: Callable[[PlanFn], T]
    ) -> T:
        """Run revision work in its own run scope and root span; every version shares it.

        Each re-plan reuses the store matches of the session's current version for items that
        did not change, so a swap searches the store only for what the swap changed.
        """
        run_id = current_run_id() or uuid.uuid4().hex
        started = time.perf_counter()
        with run_scope(run_id), _root(parts.tracer, "turn") as span:
            trace_id = run_id if span is None else format_trace_id(span.get_span_context().trace_id)

            def revised(profile: ClientProfile, edits: PlanEdits) -> PlanResult:
                matcher = (
                    self._matcher(parts.tracer, location_id=session.store_id)
                    if session.store_id is not None
                    else None
                )
                return parts.pipeline.run_for(
                    profile,
                    trace_id=trace_id,
                    edits=edits,
                    reuse=session.current.result.commerce,
                    matcher=matcher,
                )

            done = work(revised)
            self._completed("turn.completed", started, trace_id)
            return done

    def shopping_csv(self, result: PlanResult) -> str:
        """The result's shopping list as CSV, or an empty string when it has none."""
        if result.shopping_list is None:
            return ""
        return shopping_csv(
            result.shopping_list, recipes=self._parts().recipes, commerce=result.commerce
        )

    def trace(self, trace_id: str) -> tuple[dict[str, JsonValue], ...]:
        """The span records of a recent run, oldest step first; empty once it drops out."""
        recent = self._parts().recent
        return recent.spans(trace_id) if recent is not None else ()

    @property
    def recipes(self) -> Mapping[str, Recipe]:
        """Every recipe in the library, by id."""
        return self._parts().recipes

    def example_notes(self) -> tuple[BenchmarkNote, ...]:
        """The development notes, which every mode can plan; offline replays their parses."""
        return load_notes(self._settings.resolve(self._settings.paths.data_dir), "dev")

    def readiness(self) -> Readiness:
        """Check what the service needs before it may take traffic.

        Checks report only a name and a pass/fail flag: paths and hosts stay out of
        responses.
        """
        checks = [
            ReadinessCheck(
                name="kg_data", ok=self._settings.resolve(self._settings.paths.kg_dir).is_dir()
            )
        ]
        if self._settings.tracing.enabled:
            checks.append(
                ReadinessCheck(
                    name="trace_storage",
                    ok=_is_writable(self._settings.resolve(self._settings.paths.traces_dir)),
                )
            )
        return Readiness(checks=tuple(checks))

    def close(self) -> None:
        """Flush and release the trace writer."""
        if self._tracer_provider is not None:
            self._tracer_provider.shutdown()

    def _run(self, parts: _Components, plan: Callable[[str], PlanResult]) -> PlanResult:
        """Run one planning request in its own run scope and root span."""
        run_id = current_run_id() or uuid.uuid4().hex
        started = time.perf_counter()
        with run_scope(run_id), _root(parts.tracer) as span:
            trace_id = run_id if span is None else format_trace_id(span.get_span_context().trace_id)
            result = plan(trace_id)
            if span is not None:
                span.set_attribute(semconv.PLAN_STATUS, result.status)
                if result.status == "error" and result.error_code is not None:
                    span.set_attribute(semconv.ERROR_CODE, result.error_code.value)
                    span.set_status(Status(StatusCode.ERROR))
            self._completed("run.completed", started, trace_id, status=result.status)
            return result

    def _completed(self, event: str, started: float, trace_id: str, **fields: JsonValue) -> None:
        """Log how long a run or turn took, so live latency can be read from the logs."""
        _log.info(
            event,
            extra={
                "fields": {
                    "mode": self._settings.mode,
                    "trace_id": trace_id,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 3),
                    **fields,
                }
            },
        )

    def _parts(self) -> _Components:
        with self._lock:
            if self._components is None:
                self._components = self._build()
            return self._components

    def _build(self) -> _Components:
        settings = self._settings
        tracer: Tracer | None = None
        recent: RecentTraces | None = None
        if settings.tracing.enabled:
            redactor = Redactor(settings.secret_values())
            if self._tracer_provider is None:
                self._tracer_provider = create_tracer_provider(
                    settings.resolve(settings.paths.traces_dir), redactor
                )
            recent = RecentTraces(redactor, max_traces=settings.tracing.recent_traces)
            self._tracer_provider.add_span_processor(recent)
            tracer = self._tracer_provider.get_tracer("nutricart")
        kg = load_knowledge_graph(settings.resolve(settings.paths.kg_dir))
        invoker = build_invoker(
            settings,
            "llm",
            tracer=tracer,
            cache_store=build_cache_store(settings),
            fallback_store=build_fixture_store(settings),
        )
        llm = ManagedLLM(self._llm or create_llm_provider(settings), invoker)
        data_dir = settings.resolve(settings.paths.data_dir)
        parser = IntakeParser(
            llm,
            kg,
            intake=settings.intake,
            llm_settings=settings.llm,
            reference=load_reference_intakes(data_dir / REFERENCE_INTAKES),
        )
        # The library to plan from is an evaluation setting: the demo and the API always plan
        # from the project library, and only an evaluation run may name the archive.
        library = settings.eval.library
        recipes = {
            recipe.id: recipe for recipe in load_recipes(data_dir / LIBRARY_RECIPES[library])
        }
        index = load_index(settings.resolve(settings.paths.index_dir) / LIBRARY_INDEX[library])
        table = load_nutrition_table(data_dir / NUTRITION_FILE)
        planner = build_planner(
            settings, kg, recipes, index, table, step=lambda name: _step(tracer, name)
        )
        toolbox = Toolbox(
            kg=kg,
            checker=build_checker(settings, kg),
            builder=ProfileBuilder(kg, settings.intake),
            recipes=recipes,
            table=table,
            settings=settings,
            ranking=planner.ranking,
            looser_diet=lambda diet: _looser_diet(kg, diet, settings.intake.default_diet),
        )
        agent = RevisionAgent(
            llm,
            toolbox,
            recipes,
            agent=settings.agent,
            llm_settings=settings.llm,
            step=lambda name: _step(tracer, name),
        )
        explainer = Explainer(
            llm,
            table,
            explain=settings.explain,
            nutrition=settings.nutrition,
            llm_settings=settings.llm,
        )
        baseline = SinglePromptBaseline(
            llm,
            baseline=settings.baseline,
            intake=settings.intake,
            llm_settings=settings.llm,
        )
        pipeline = Pipeline(
            parse=self.parse_intake,
            planner=planner,
            recipes=recipes,
            table=table,
            name_of=lambda kg_id: normalize_name(kg.buy_name(kg_id)),
            matcher=self._matcher(tracer),
            settings=settings,
            step=lambda name: _step(tracer, name),
        )
        return _Components(
            tracer=tracer,
            recent=recent,
            kg=kg,
            parser=parser,
            planner=planner,
            pipeline=pipeline,
            recipes=recipes,
            table=table,
            toolbox=toolbox,
            agent=agent,
            explainer=explainer,
            baseline=baseline,
        )

    def _matcher(
        self, tracer: Tracer | None, *, location_id: str | None = None
    ) -> ProductMatcher | None:
        """The store matcher, or ``None`` when store matching is off.

        Commerce replies are never cached or recorded, because the store's terms forbid
        keeping them. Offline mode is the exception that proves the rule: its cache is the
        committed fixtures of invented products, and a live failure never falls back to them.
        """
        settings = self._settings
        if not settings.commerce.enabled:
            return None
        invoker = build_invoker(
            settings,
            "commerce",
            tracer=tracer,
            cache_store=build_fixture_store(settings) if settings.mode == "offline" else None,
        )
        store = ManagedCommerce(self._commerce or create_commerce(settings), invoker)
        commerce_settings = (
            settings.commerce
            if location_id is None
            else settings.commerce.model_copy(update={"location_id": location_id})
        )
        return ProductMatcher(
            store, commerce_settings, rate_per_s=settings.rate_limits.commerce.rate_per_s
        )


def build_checker(settings: Settings, kg: KnowledgeGraph) -> KnowledgeGraphChecker:
    """The safety checker the settings name: the knowledge graph, or keywords for A2."""
    if settings.eval.checker == "keyword":
        return KeywordChecker(kg)
    return KnowledgeGraphChecker(kg)


def build_planner(
    settings: Settings,
    kg: KnowledgeGraph,
    recipes: Mapping[str, Recipe],
    index: RecipeIndex,
    table: Mapping[str, IngredientNutrition],
    *,
    step: StepScope | None = None,
) -> Planner:
    """The planner with its checker, retriever and reranker, as the service runs it."""
    checker = build_checker(settings, kg)
    per_serving = {key: recipe_per_serving(value, table) for key, value in recipes.items()}
    return Planner(
        checker=checker,
        retriever=DenseRetriever(index, recipes, feedback_weight=settings.agent.feedback_weight),
        reranker=ProfileReranker(index, recipes, per_serving, settings),
        index=index,
        recipes=recipes,
        table=table,
        settings=settings,
        members=checker.members,
        looser_diet=lambda diet: _looser_diet(kg, diet, settings.intake.default_diet),
        **({"step": step} if step is not None else {}),
    )


def button_text(action: PlanAction) -> str:
    """How a button's action reads in the conversation, such as "swap Tuesday dinner"."""
    meal = (
        meal_name(action.day, action.slot)
        if isinstance(action, SwapRecipe | RemoveIngredient | LockRecipe)
        else ""
    )
    match action:
        case SwapRecipe():
            return f"swap {meal}"
        case RemoveIngredient():
            return f"remove {action.ingredient} from {meal}"
        case LockRecipe():
            return f"lock {meal}"
        case AddExclusion():
            return f"exclude {action.food}"
        case _:
            return action.kind.replace("_", " ")


@contextmanager
def _root(tracer: Tracer | None, name: str = "run") -> Iterator[Span | None]:
    """The span every step of one run or turn hangs from, so it shares one trace id."""
    if tracer is None:
        yield None
        return
    with tracer.start_as_current_span(
        name, record_exception=False, set_status_on_exception=False
    ) as span:
        span.set_attribute(semconv.STEP, name)
        if (run_id := current_run_id()) is not None:
            span.set_attribute(semconv.RUN_ID, run_id)
        yield span


@contextmanager
def _step(tracer: Tracer | None, step: str) -> Iterator[Span | None]:
    """A span for one pipeline step, recording the error code of a failure."""
    step_started(step)
    if tracer is None:
        yield None
        return
    with tracer.start_as_current_span(
        f"step.{step}", record_exception=False, set_status_on_exception=False
    ) as span:
        span.set_attribute(semconv.STEP, step)
        if (run_id := current_run_id()) is not None:
            span.set_attribute(semconv.RUN_ID, run_id)
        try:
            yield span
        except Exception as exc:
            code = exc.code if isinstance(exc, NutriCartError) else ErrorCode.INTERNAL_ERROR
            span.set_attribute(semconv.ERROR_CODE, code.value)
            span.set_status(Status(StatusCode.ERROR))
            raise
        span.set_status(Status(StatusCode.OK))


def _looser_diet(kg: KnowledgeGraph, diet: str, default: str) -> str:
    """The diet one step looser: the nearest one it includes, else the default diet."""
    included = kg.diets_in_force(diet)
    return included[1] if len(included) > 1 else default


def _is_writable(directory: Path) -> bool:
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=directory):
            return True
    except OSError:
        return False
