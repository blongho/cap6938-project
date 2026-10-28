# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The agent loop: the model chooses actions, the tools run them, and the model sees results.

One turn answers one request. Each step sends the model the plan, the conversation, the
request and the results of the turn's actions so far, and gets back one decision: an action,
or the reply that ends the turn. A turn runs at most a configured number of actions; an
``ask`` ends it at once. In single-step mode (ablation A6) the first decision is the whole
turn: its action runs and the model never sees the result. The model's decision is strict
structured output, validated twice: against the schema, then as a typed action, so a
malformed or incomplete decision is reported back to the model instead of being run.

Every request is one keyed call through the middleware chain, as intake parsing is, so a
recorded turn replays offline. A request nobody recorded meets a cache miss in offline mode,
and the turn says that free text needs live mode instead of failing.
"""

import re
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from typing import Final

from pydantic import ValidationError

from nutricart.agent.actions import ActionError, to_action
from nutricart.agent.session import RevisionSession
from nutricart.agent.tools import PlanFn, Toolbox
from nutricart.config import AgentSettings, LlmSettings
from nutricart.domain.errors import ErrorCode, ExternalServiceError, InvalidInput
from nutricart.domain.llm_schema import strict_json_schema
from nutricart.domain.models import (
    AgentDecision,
    LLMMessage,
    LLMRequest,
    PlanAction,
    Recipe,
    ToolOutcome,
)
from nutricart.explain.rag import supported_reply
from nutricart.parser.intake import clean_note
from nutricart.ports.llm import LLMProvider
from nutricart.prompts import combined_hash, load_prompt

StepScope = Callable[[str], AbstractContextManager[object]]

OFFLINE: Final = (
    "Offline mode answers only the suggested requests, whose replies are recorded. "
    "Free text needs live mode; the recipe buttons work in every mode."
)
_UNAVAILABLE: Final = (
    "The language model is unavailable right now, so this request was not handled. "
    "The recipe buttons still work."
)
_UNSUPPORTED: Final = (
    "(A sentence was left out because it stated a number the plan's facts do not contain.)"
)
_TAGS: Final = re.compile(r"<\s*/?\s*(?:plan|conversation|request|results)\b[^>]*>", re.IGNORECASE)
_BYTES_PER_CHAR: Final = 4


@dataclass(frozen=True, slots=True)
class Turn:
    """What one request produced; ``error_code`` is set when a model call failed."""

    reply: str
    outcomes: tuple[ToolOutcome, ...]
    asked: bool = False
    needs_live: bool = False
    error_code: ErrorCode | None = None


def _no_scope(_: str) -> AbstractContextManager[object]:
    return nullcontext()


class RevisionAgent:
    """Runs revision turns with a language model choosing the actions."""

    def __init__(
        self,
        llm: LLMProvider,
        toolbox: Toolbox,
        recipes: Mapping[str, Recipe],
        *,
        agent: AgentSettings,
        llm_settings: LlmSettings,
        step: StepScope = _no_scope,
    ) -> None:
        """Create the agent.

        Args:
            llm: The provider, already wrapped in the middleware chain.
            toolbox: Runs the actions.
            recipes: The recipe library, to name recipes in the plan the model sees.
            agent: Turn budget and history length.
            llm_settings: Model, sampling and token budget.
            step: Opens a scope around each action, such as a trace span.
        """
        self._llm = llm
        self._toolbox = toolbox
        self._recipes = recipes
        self._agent = agent
        self._llm_settings = llm_settings
        self._step = step
        system = load_prompt("agent_system.j2")
        self._turn_prompt = load_prompt("agent_turn.j2")
        self._prompt_hash = combined_hash(system, self._turn_prompt)
        self._system = system.render()
        self._schema = strict_json_schema(AgentDecision)

    @property
    def prompt_hash(self) -> str:
        """The hash of the templates the agent uses."""
        return self._prompt_hash

    def clean(self, message: str) -> str:
        """The request as the agent reads it: limited, normalized and unable to fake tags.

        Raises:
            InvalidInput: The request is empty or longer than the configured limit.
        """
        limit = self._agent.max_message_chars
        if len(message) > limit:
            raise InvalidInput(errors={"message": [f"A request is at most {limit} characters."]})
        text = clean_note(message, max_bytes=limit * _BYTES_PER_CHAR)
        return _TAGS.sub("[tag removed]", text)

    def turn(self, session: RevisionSession, message: str, plan: PlanFn) -> Turn:
        """Answer one request. The caller holds the session's lock.

        Raises:
            InvalidInput: The request is empty or too long.
        """
        request = self.clean(message)
        outcomes: list[ToolOutcome] = []
        results: list[str] = []
        budget = self._agent.max_actions_per_turn
        while (left := budget - len(results)) >= 0:
            if self._agent.single_step and results:
                break
            try:
                decision = self._decide(session, request, results, left)
            except ExternalServiceError as exc:
                if exc.code is ErrorCode.CACHE_MISS:
                    return Turn(
                        self._summary(outcomes, OFFLINE),
                        tuple(outcomes),
                        needs_live=True,
                        error_code=exc.code,
                    )
                return Turn(
                    self._summary(outcomes, _UNAVAILABLE), tuple(outcomes), error_code=exc.code
                )
            if not isinstance(decision, str) and decision.action == "reply":
                reply = self._grounded((decision.text or "").strip(), request, outcomes)
                return Turn(reply or self._summary(outcomes, ""), tuple(outcomes))
            if left == 0:
                break
            if isinstance(decision, str):
                results.append(decision)
                continue
            try:
                action = to_action(decision)
            except ActionError as exc:
                results.append(f"not run: {exc}")
                continue
            if any(outcome.action == action for outcome in outcomes):
                results.append(f"not run: {action.kind} already ran this turn with these fields.")
                continue
            outcome = self._run(session, action, plan)
            outcomes.append(outcome)
            results.append(_describe(outcome))
            if outcome.status == "asked":
                return Turn(outcome.message, tuple(outcomes), asked=True)
        # The budget is spent: the turn ends with what was done.
        return Turn(self._summary(outcomes, ""), tuple(outcomes))

    def _run(self, session: RevisionSession, action: PlanAction, plan: PlanFn) -> ToolOutcome:
        with self._step(f"agent.{action.kind}"):
            return self._toolbox.apply(session, action, plan)

    def _decide(
        self, session: RevisionSession, request: str, results: Sequence[str], left: int
    ) -> AgentDecision | str:
        """The model's next decision, or a note on why its reply could not be used."""
        history = (
            session.conversation[-self._agent.history_turns :] if self._agent.history_turns else []
        )
        user = self._turn_prompt.render(
            plan=self._toolbox.describe(session),
            history=history,
            request=request,
            results=results,
            left=max(left, 0),
        )
        response = self._llm.complete(
            LLMRequest(
                model=self._llm_settings.model,
                messages=(
                    LLMMessage(role="system", content=self._system),
                    LLMMessage(role="user", content=user),
                ),
                temperature=self._llm_settings.temperature,
                max_tokens=self._llm_settings.max_tokens,
                reasoning_effort=self._llm_settings.reasoning_effort,
                json_schema=self._schema,
                prompt_hash=self._prompt_hash,
            )
        )
        try:
            return AgentDecision.model_validate_json(response.text)
        except ValidationError:
            return "not run: the reply did not match the schema. Reply with one valid action."

    @staticmethod
    def _grounded(reply: str, request: str, outcomes: Sequence[ToolOutcome]) -> str:
        """An answer to a question keeps only the sentences whose numbers the turn gave it.

        After ``explain``, every number in the reply must appear in the request or in what
        this turn's actions returned; a sentence with any other number is dropped.
        """
        if not reply or not any(outcome.status == "explained" for outcome in outcomes):
            return reply
        sources = [request, *(o.message for o in outcomes), *(f for o in outcomes for f in o.facts)]
        kept, dropped = supported_reply(reply, sources)
        if dropped:
            return " ".join(filter(None, (kept, _UNSUPPORTED)))
        return kept

    def _summary(self, outcomes: Sequence[ToolOutcome], note: str) -> str:
        done = [outcome.message for outcome in outcomes if outcome.status != "explained"]
        parts = [*done, note] if note else done
        return " ".join(parts) or "Nothing changed."


def _describe(outcome: ToolOutcome) -> str:
    """One action's result as the model reads it."""
    fields = outcome.action.model_dump(exclude={"kind"}, exclude_none=True)
    arguments = ", ".join(f"{key}={value}" for key, value in fields.items())
    lines = [f"{outcome.action.kind}({arguments}) -> {outcome.status}: {outcome.message}"]
    lines += [f"   {fact}" for fact in outcome.facts]
    return "\n".join(lines)
