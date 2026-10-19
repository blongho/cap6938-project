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
from typing import Final, get_args

from pydantic import ValidationError

from nutricart.config import IntakeSettings, LlmSettings
from nutricart.domain.errors import InvalidInput, ParseError, validation_messages
from nutricart.domain.llm_schema import strict_json_schema
from nutricart.domain.models import (
    ClientProfile,
    IntakeExtraction,
    LLMMessage,
    LLMRequest,
)
from nutricart.domain.vocabulary import Diet
from nutricart.kg.loader import KnowledgeGraph, NodeKind
from nutricart.parser.profile import ProfileBuilder
from nutricart.ports.llm import LLMProvider
from nutricart.prompts import combined_hash, load_prompt

_log = logging.getLogger(__name__)

_DELIMITER: Final = re.compile(r"<\s*/?\s*intake_note\b[^>]*>", re.IGNORECASE)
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
    ) -> None:
        """Prepare the prompts and schema once; they are the same for every note.

        Args:
            llm: The provider, already wrapped in the middleware chain.
            kg: The knowledge graph the profile's vocabulary comes from.
            intake: Note limits, re-prompt budget and defaults.
            llm_settings: Model, sampling and token budget.
        """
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

    def parse(self, note: str) -> ClientProfile:
        """Parse a note.

        Raises:
            InvalidInput: The note is empty or too large.
            ParseError: The model's reply never validated, or the note lacks a fact the plan
                needs. ``errors`` names each problem without echoing the note.
            ExternalServiceError: The provider failed after the middleware's retries.
        """
        text = clean_note(note, max_bytes=self._intake.max_note_bytes)
        delimited = _DELIMITER.sub("[tag removed]", text)
        base = (
            LLMMessage(role="system", content=self._system_text),
            LLMMessage(role="user", content=self._note_prompt.render(note=delimited)),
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
            profile = self._builder.build(extraction)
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
