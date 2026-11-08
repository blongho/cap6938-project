# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Intake parser: the language model reads a note, and code turns it into a profile.

The note is untrusted. It is size-checked, normalized and passed to the model only as
delimited data, and the model's reply is accepted only after it validates against the
extraction schema. A reply that fails validation is re-asked a bounded number of times with
the reasons, then the parse fails with :class:`ParseError`.
"""

import hashlib
import logging
import re
import unicodedata
from collections.abc import Sequence
from typing import Final, get_args

from pydantic import ValidationError

from nutricart.config import IntakeSettings, LlmSettings
from nutricart.domain.errors import InvalidInput, ParseError, validation_messages
from nutricart.domain.llm_schema import strict_json_schema
from nutricart.domain.models import (
    ClarifyingAnswer,
    ClientProfile,
    IntakeExtraction,
    LLMMessage,
    LLMRequest,
    MealType,
)
from nutricart.domain.vocabulary import Diet
from nutricart.kg.loader import KnowledgeGraph, NodeKind
from nutricart.nutrition.reference_intake import QUESTION, ReferenceIntakes, energy_guidance
from nutricart.parser.profile import ProfileBuilder
from nutricart.ports.llm import LLMProvider
from nutricart.prompts import combined_hash, load_prompt

_log = logging.getLogger(__name__)

_DELIMITER: Final = re.compile(r"<\s*/?\s*(?:intake_note|answers)\b[^>]*>", re.IGNORECASE)
_KEPT_CONTROLS: Final = frozenset("\n\t")
_UNREADABLE = "The intake note could not be read reliably. Rephrase the note and try again."


def clean_note(note: str, *, max_bytes: int) -> str:
    """Normalize a note and enforce its limits.

    The size is checked before any processing, so an oversized body costs nothing. Control
    and format characters other than newlines and tabs are removed, which also strips
    invisible bidirectional overrides.

    Raises:
        InvalidInput: The note is empty or larger than ``max_bytes`` in UTF-8.
    """
    if len(note.encode("utf-8", errors="replace")) > max_bytes:
        raise InvalidInput(errors={"note": [f"The note must be at most {max_bytes} bytes."]})
    text = unicodedata.normalize("NFC", note)
    text = "".join(
        char for char in text if char in _KEPT_CONTROLS or unicodedata.category(char)[0] != "C"
    ).strip()
    if not text:
        raise InvalidInput(errors={"note": ["The note is empty."]})
    return text


_MEAL_WORDS: Final[dict[str, MealType]] = {
    "breakfast": "breakfast",
    "lunch": "lunch",
    "dinner": "dinner",
    "supper": "dinner",
    "snack": "snack",
}
_MEAL_WORD: Final = re.compile(r"\b(" + "|".join(_MEAL_WORDS) + r")e?s?\b", re.IGNORECASE)


def _meals_named(text: str) -> set[MealType]:
    """Every meal a text names, such as dinner for "dinner is at her daughter's"."""
    return {_MEAL_WORDS[match.lower()] for match in _MEAL_WORD.findall(text)}


def delimit(text: str) -> str:
    """``text`` with every tag that delimits data removed, so it cannot close its own block."""
    return _DELIMITER.sub("[tag removed]", text)


def note_with_answers(note: str, answers: Sequence[ClarifyingAnswer]) -> str:
    """The note followed by each question NutriCart asked and the dietitian's answer.

    This is the session's record of the note, for "Add to note". The model is never sent this
    text: it reads the answers in their own block (:meth:`IntakeParser.parse`).
    """
    exchanges = [
        f"NutriCart asked: {item.question}\nThe dietitian answered: {item.answer}"
        for item in answers
    ]
    return "\n\n".join([note.strip(), *exchanges])


def note_digest(note: str) -> str:
    """The note's SHA-256, which logs and traces record instead of its text."""
    return hashlib.sha256(note.encode("utf-8")).hexdigest()


class IntakeParser:
    """Parses one intake note into a :class:`ClientProfile`."""

    def __init__(
        self,
        llm: LLMProvider,
        kg: KnowledgeGraph,
        *,
        intake: IntakeSettings,
        llm_settings: LlmSettings,
        reference: ReferenceIntakes,
    ) -> None:
        """Prepare the prompts and schema once; they are the same for every note.

        Args:
            llm: The provider, already wrapped in the middleware chain.
            kg: The knowledge graph the profile's vocabulary comes from.
            intake: Note limits, re-prompt budget and defaults.
            llm_settings: Model, sampling and token budget.
            reference: Reference calorie intakes, suggested when a note gives no target.
        """
        self._reference = reference
        self._llm = llm
        self._intake = intake
        self._llm_settings = llm_settings
        self._builder = ProfileBuilder(kg, intake)
        system = load_prompt("intake_system.j2")
        self._note_prompt = load_prompt("intake_note.j2")
        self._reprompt = load_prompt("intake_reprompt.j2")
        self._prompt_hash = combined_hash(system, self._note_prompt, self._reprompt)
        self._system_text = system.render(
            diets=[kg.label(NodeKind.DIET, diet) for diet in get_args(Diet)]
        )
        self._schema = strict_json_schema(IntakeExtraction)

    @property
    def prompt_hash(self) -> str:
        """The hash of every template this parser uses, for traces and run manifests."""
        return self._prompt_hash

    def parse(self, note: str, answers: Sequence[ClarifyingAnswer] = ()) -> ClientProfile:
        """Parse a note, with the dietitian's answers to questions NutriCart asked about it.

        The answers go to the model in their own block after the note, never inside it, so
        text in the note cannot pass itself off as an answer.

        Raises:
            InvalidInput: The note is empty or too large.
            ParseError: The model's reply never validated, or the note lacks a fact the plan
                needs. ``errors`` names each problem without echoing the note.
            ExternalServiceError: The provider failed after the middleware's retries.
        """
        text = clean_note(note, max_bytes=self._intake.max_note_bytes)
        delimited = delimit(text)
        replies = [
            {
                "question": delimit(item.question),
                "answer": delimit(clean_note(item.answer, max_bytes=self._intake.max_note_bytes)),
            }
            for item in answers
        ]
        base = (
            LLMMessage(role="system", content=self._system_text),
            LLMMessage(
                role="user", content=self._note_prompt.render(note=delimited, answers=replies)
            ),
        )
        messages: tuple[LLMMessage, ...] = base
        problems: dict[str, list[str]] = {}
        for attempt in range(1, self._intake.reprompts + 2):
            response = self._llm.complete(self._request(messages))
            try:
                extraction = IntakeExtraction.model_validate_json(response.text)
            except ValidationError as exc:
                problems = validation_messages(exc, whole="reply")
                feedback = [f"{key}: {msg}" for key, msgs in problems.items() for msg in msgs]
                messages = (
                    *base,
                    LLMMessage(role="user", content=self._reprompt.render(problems=feedback)),
                )
                _log.warning(
                    "intake.reply_invalid",
                    extra={"fields": {"attempt": attempt, "note_sha256": note_digest(text)}},
                )
                continue
            said = " ".join([text, *(item.answer for item in answers)])
            try:
                profile = self._builder.build(extraction)
            except ParseError as exc:
                if extraction.kcal_per_day is not None:
                    raise
                # No target: ask for one, with the reference intakes the note's words point
                # to, instead of only refusing (ADR-054). Nothing is planned until answered.
                guidance = energy_guidance(said, self._reference, self._intake.energy_floor_kcal)
                raise ParseError(QUESTION, errors={"kcal_per_day": list(guidance)}) from exc
            if profile.meals_cover_day and _meals_named(said) - set(profile.meal_slots):
                # The note names a meal it does not plan, so the client eats it elsewhere and
                # the planned meals cannot carry the whole day, whatever the model read.
                profile = profile.model_copy(update={"meals_cover_day": False})
            _log.info(
                "intake.parsed",
                extra={
                    "fields": {
                        "attempts": attempt,
                        "ambiguities": len(profile.ambiguities),
                        "note_sha256": note_digest(text),
                    }
                },
            )
            return profile
        raise ParseError(_UNREADABLE, errors=problems)

    def _request(self, messages: tuple[LLMMessage, ...]) -> LLMRequest:
        return LLMRequest(
            model=self._llm_settings.model,
            messages=messages,
            temperature=self._llm_settings.temperature,
            max_tokens=self._llm_settings.max_tokens,
            reasoning_effort=self._llm_settings.reasoning_effort,
            json_schema=self._schema,
            prompt_hash=self._prompt_hash,
        )
