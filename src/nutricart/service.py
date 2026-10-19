# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The application service: the single entry point every interface calls.

The CLI, API, UI and evaluation harness hold no business logic. Each one adapts its input
to a call on this class and its result to its own output format.
"""

import logging
import tempfile
import threading
import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.trace import Span, Status, StatusCode, Tracer, format_trace_id
from pydantic import JsonValue

from nutricart.benchmark import load_notes
from nutricart.config import Settings
from nutricart.domain.errors import ErrorCode, NutriCartError
from nutricart.domain.models import (
    BenchmarkNote,
    ClientProfile,
    MealProposal,
    PlanResult,
    Readiness,
    ReadinessCheck,
    Recipe,
)
from nutricart.kg.loader import KnowledgeGraph, NodeKind, load_knowledge_graph, normalize_name
from nutricart.kg.reasoner import KnowledgeGraphChecker
from nutricart.middleware.commerce import ManagedCommerce
from nutricart.middleware.llm import ManagedLLM
from nutricart.middleware.stack import build_cache_store, build_fixture_store, build_invoker
from nutricart.nutrition.table import NUTRITION_FILE, load_nutrition_table
from nutricart.observability import semconv
from nutricart.observability.context import current_run_id, run_scope
from nutricart.observability.redaction import Redactor
from nutricart.observability.tracing import RecentTraces, create_tracer_provider
from nutricart.parser.intake import IntakeParser, note_digest
from nutricart.pipeline import Pipeline
from nutricart.planner.propose import Planner
from nutricart.ports.commerce import CommercePort
from nutricart.ports.llm import LLMProvider
from nutricart.recipes.library import RECIPES_FILE, load_recipes
from nutricart.registry import create_commerce, create_llm_provider
from nutricart.retrieval.dense import DenseRetriever
from nutricart.retrieval.index import load_index
from nutricart.shopping.export import shopping_csv
from nutricart.shopping.match import ProductMatcher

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
        tracer_provider: TracerProvider | None = None,
    ) -> None:
        """Create the service from validated settings.

        Args:
            settings: Validated settings.
            llm: Replaces the configured provider, for tests. It still runs inside the
                middleware chain.
            commerce: Replaces the configured store, for tests. It still runs inside the
                middleware chain.
            tracer_provider: Replaces the JSONL trace writer, for tests.
        """
        self._settings = settings
        self._llm = llm
        self._commerce = commerce
        self._tracer_provider = tracer_provider
        self._components: _Components | None = None
        self._lock = threading.Lock()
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

    def parse_intake(self, note: str) -> ClientProfile:
        """Parse an intake note into a client profile.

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
            return parts.parser.parse(note)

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

    def plan(self, note: str) -> PlanResult:
        """Plan a week and its shopping list for an intake note.

        Every expected outcome is a status on the result: a note to clarify, an infeasible
        week, an external failure or a plan, possibly without store matches.

        Raises:
            InvalidInput: The note is empty or too large.
        """
        parts = self._parts()
        return self._run(parts, lambda trace_id: parts.pipeline.run(note, trace_id=trace_id))

    def plan_for(self, profile: ClientProfile) -> PlanResult:
        """Plan a week and its shopping list for a profile that is already parsed."""
        parts = self._parts()
        return self._run(parts, lambda trace_id: parts.pipeline.run_for(profile, trace_id=trace_id))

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
        with run_scope(run_id), _root(parts.tracer) as span:
            trace_id = run_id if span is None else format_trace_id(span.get_span_context().trace_id)
            result = plan(trace_id)
            if span is not None:
                span.set_attribute(semconv.PLAN_STATUS, result.status)
                if result.status == "error" and result.error_code is not None:
                    span.set_attribute(semconv.ERROR_CODE, result.error_code.value)
                    span.set_status(Status(StatusCode.ERROR))
            return result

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
        parser = IntakeParser(llm, kg, intake=settings.intake, llm_settings=settings.llm)
        data_dir = settings.resolve(settings.paths.data_dir)
        recipes = {recipe.id: recipe for recipe in load_recipes(data_dir / RECIPES_FILE)}
        index = load_index(settings.resolve(settings.paths.index_dir))
        table = load_nutrition_table(data_dir / NUTRITION_FILE)
        planner = Planner(
            checker=KnowledgeGraphChecker(kg),
            retriever=DenseRetriever(index, recipes),
            index=index,
            recipes=recipes,
            table=table,
            settings=settings,
            step=lambda name: _step(tracer, name),
        )
        pipeline = Pipeline(
            parse=self.parse_intake,
            planner=planner,
            recipes=recipes,
            table=table,
            name_of=lambda kg_id: normalize_name(kg.label(NodeKind.INGREDIENT, kg_id)),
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
        )

    def _matcher(self, tracer: Tracer | None) -> ProductMatcher | None:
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
        return ProductMatcher(store, settings.commerce)


@contextmanager
def _root(tracer: Tracer | None) -> Iterator[Span | None]:
    """The span every step of one planning run hangs from, so the run shares one trace id."""
    if tracer is None:
        yield None
        return
    with tracer.start_as_current_span(
        "run", record_exception=False, set_status_on_exception=False
    ) as span:
        span.set_attribute(semconv.STEP, "run")
        if (run_id := current_run_id()) is not None:
            span.set_attribute(semconv.RUN_ID, run_id)
        yield span


@contextmanager
def _step(tracer: Tracer | None, step: str) -> Iterator[Span | None]:
    """A span for one pipeline step, recording the error code of a failure."""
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


def _is_writable(directory: Path) -> bool:
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=directory):
            return True
    except OSError:
        return False
