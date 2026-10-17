# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Language capability: parse notes, phrase questions, write grounded explanations.

The port deliberately offers no tools and no actions. Its output is untrusted text that the
caller validates, and it never selects recipes or decides safety (ADR-001).
"""

from typing import Protocol

from nutricart.domain.models import LLMRequest, LLMResponse


class LLMProvider(Protocol):
    """A chat-completion provider (Groq, Ollama, replay fixtures, ...)."""

    @property
    def name(self) -> str:
        """Registry name, recorded in traces and run manifests."""
        ...

    def complete(self, request: LLMRequest) -> LLMResponse:
        """Return one completion for ``request``."""
        ...
