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
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.trace import Span, Status, StatusCode, Tracer

from nutricart.config import Settings
from nutricart.domain.errors import ErrorCode, NutriCartError
from nutricart.domain.models import ClientProfile, MealProposal, Readiness, ReadinessCheck
from nutricart.kg.loader import KnowledgeGraph, load_knowledge_graph
from nutricart.kg.reasoner import KnowledgeGraphChecker
from nutricart.middleware.llm import ManagedLLM
from nutricart.middleware.stack import build_cache_store, build_fixture_store, build_invoker
from nutricart.nutrition.table import NUTRITION_FILE, load_nutrition_table
from nutricart.observability import semconv
from nutricart.observability.context import current_run_id, run_scope
from nutricart.observability.redaction import Redactor
from nutricart.observability.tracing import create_tracer_provider
from nutricart.parser.intake import IntakeParser, note_digest
from nutricart.planner.propose import Planner
from nutricart.ports.llm import LLMProvider
from nutricart.recipes.library import RECIPES_FILE, load_recipes
from nutricart.registry import create_llm_provider
from nutricart.retrieval.dense import DenseRetriever
from nutricart.retrieval.index import load_index

_log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class _Components:
    tracer: Tracer | None
    kg: KnowledgeGraph
    parser: IntakeParser
    planner: Planner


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
        tracer_provider: TracerProvider | None = None,
    ) -> None:
        """Create the service from validated settings.

        Args:
            settings: Validated settings.
            llm: Replaces the configured provider, for tests. It still runs inside the
                middleware chain.
            tracer_provider: Replaces the JSONL trace writer, for tests.
        """
        self._settings = settings
        self._llm = llm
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

    def _parts(self) -> _Components:
        with self._lock:
            if self._components is None:
                self._components = self._build()
            return self._components

    def _build(self) -> _Components:
        settings = self._settings
        tracer: Tracer | None = None
        if settings.tracing.enabled:
            if self._tracer_provider is None:
                self._tracer_provider = create_tracer_provider(
                    settings.resolve(settings.paths.traces_dir),
                    Redactor(settings.secret_values()),
                )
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
        planner = Planner(
            checker=KnowledgeGraphChecker(kg),
            retriever=DenseRetriever(index, recipes),
            index=index,
            recipes=recipes,
            table=load_nutrition_table(data_dir / NUTRITION_FILE),
            settings=settings,
            step=lambda name: _step(tracer, name),
        )
        return _Components(tracer=tracer, kg=kg, parser=parser, planner=planner)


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
