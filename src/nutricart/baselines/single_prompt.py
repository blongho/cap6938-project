# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""A0: one model call turns a note into a week and its shopping list, with no tools.

It answers the question "is NutriCart more than prompting?" (ADR-046). The note is passed as
delimited data exactly as the parser passes it, and the reply must validate against
:class:`BaselinePlan`. There is no re-prompt: one call is the baseline's whole budget. Its
plan is scored by the same checker and verifier as NutriCart's, and it never sees the scores.
"""

from collections.abc import Callable
from decimal import Decimal
from typing import Final

from pydantic import ValidationError

from nutricart.config import BaselineSettings, IntakeSettings, LlmSettings
from nutricart.domain.errors import ParseError, validation_messages
from nutricart.domain.llm_schema import strict_json_schema
from nutricart.domain.models import (
    BaselineMeal,
    BaselinePlan,
    IngredientLine,
    LLMMessage,
    LLMRequest,
    Recipe,
)
from nutricart.parser.intake import clean_note, delimit
from nutricart.ports.llm import LLMProvider
from nutricart.prompts import combined_hash, load_prompt

_INVALID: Final = "The baseline's reply did not match its schema."
SOURCE: Final = "A0 single-prompt baseline"
LICENSE: Final = "NOASSERTION"


def as_recipes(
    plan: BaselinePlan, resolve: Callable[[str], str | None]
) -> tuple[tuple[BaselineMeal, Recipe], ...]:
    """Each baseline meal as a one-serving recipe, so the checker and verifier can judge it.

    ``resolve`` maps a food name to its knowledge-graph id; a name it cannot resolve keeps no
    id, and the checker then rejects the line as unknown.
    """
    return tuple(
        (
            meal,
            Recipe(
                id=f"a0-{meal.day}-{meal.slot}-{number}",
                title=meal.title,
                meal_types=frozenset({meal.slot}),
                servings=1,
                ingredients=tuple(
                    IngredientLine(
                        raw=f"{item.grams} g {item.name}",
                        name=item.name,
                        quantity=Decimal(item.grams),
                        unit="g",
                        kg_id=resolve(item.name),
                    )
                    for item in meal.ingredients
                ),
                source=SOURCE,
                license=LICENSE,
            ),
        )
        for number, meal in enumerate(plan.meals, start=1)
    )


class SinglePromptBaseline:
    """Asks the model for a whole plan in one call."""

    def __init__(
        self,
        llm: LLMProvider,
        *,
        baseline: BaselineSettings,
        intake: IntakeSettings,
        llm_settings: LlmSettings,
    ) -> None:
        """Prepare the prompts and schema once.

        Args:
            llm: The provider, already wrapped in the middleware chain.
            baseline: The call's output budget.
            intake: The note size limit, shared with the parser.
            llm_settings: Model and sampling, shared with the parser.
        """
        self._llm = llm
        self._baseline = baseline
        self._intake = intake
        self._llm_settings = llm_settings
        system = load_prompt("baseline_system.j2")
        self._note_prompt = load_prompt("baseline_note.j2")
        self._prompt_hash = combined_hash(system, self._note_prompt)
        self._system_text = system.render()
        self._schema = strict_json_schema(BaselinePlan)

    @property
    def prompt_hash(self) -> str:
        """The hash of the templates the baseline uses, for traces and run manifests."""
        return self._prompt_hash

    def plan(self, note: str) -> BaselinePlan:
        """Ask for the week.

        Raises:
            InvalidInput: The note is empty or too large.
            ParseError: The reply did not validate.
            ExternalServiceError: The provider failed after the middleware's retries.
        """
        request = self.request(note)
        response = self._llm.complete(request)
        try:
            return BaselinePlan.model_validate_json(response.text)
        except ValidationError as exc:
            raise ParseError(_INVALID, errors=validation_messages(exc, whole="reply")) from None

    def request(self, note: str) -> LLMRequest:
        """Build the same request used for planning, without making a model call."""
        text = clean_note(note, max_bytes=self._intake.max_note_bytes)
        return LLMRequest(
            model=self._llm_settings.model,
            messages=(
                LLMMessage(role="system", content=self._system_text),
                LLMMessage(role="user", content=self._note_prompt.render(note=delimit(text))),
            ),
            temperature=self._llm_settings.temperature,
            max_tokens=self._baseline.max_tokens,
            reasoning_effort=self._llm_settings.reasoning_effort,
            json_schema=self._schema,
            prompt_hash=self._prompt_hash,
        )
