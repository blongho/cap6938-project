# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""One redactor for logs and traces (implementation plan §13.4).

Known secret values are replaced exactly; credential-shaped strings are caught by pattern
as defence in depth for values that never passed through settings, such as a header echoed
in an upstream error.
"""

import re
from collections.abc import Iterable, Mapping
from typing import Final

from pydantic import JsonValue

PLACEHOLDER: Final = "[REDACTED]"
_MIN_SECRET_LENGTH: Final = 4
_PATTERNS: Final[tuple[tuple[re.Pattern[str], str], ...]] = (
    (re.compile(r"(?i)\bbearer\s+[a-z0-9._~+/=-]+"), f"Bearer {PLACEHOLDER}"),
    (re.compile(r"\bgsk_[A-Za-z0-9]{16,}\b"), PLACEHOLDER),
    (
        re.compile(
            r"(?i)\b(api[_-]?key|access[_-]?token|secret|password|authorization)"
            r"(\"?'?\s*[:=]\s*\"?'?)[^\s\"'&,;]+"
        ),
        rf"\1\2{PLACEHOLDER}",
    ),
)


class Redactor:
    """Removes secrets from text and JSON-like values before they are written anywhere."""

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        """Create a redactor.

        Args:
            secrets: Exact values to remove. Longest first, so a secret that contains
                another is removed whole.
        """
        self._secrets = sorted(
            {value for value in secrets if len(value) >= _MIN_SECRET_LENGTH},
            key=len,
            reverse=True,
        )

    def redact(self, text: str) -> str:
        """Return ``text`` with every known secret and credential-shaped token removed."""
        for secret in self._secrets:
            text = text.replace(secret, PLACEHOLDER)
        for pattern, replacement in _PATTERNS:
            text = pattern.sub(replacement, text)
        return text

    def redact_value(self, value: JsonValue) -> JsonValue:
        """Redact every string inside a JSON-like value, keys included."""
        if isinstance(value, str):
            return self.redact(value)
        if isinstance(value, list):
            return [self.redact_value(item) for item in value]
        if isinstance(value, dict):
            return self.redact_mapping(value)
        return value

    def redact_mapping(self, value: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
        """Redact a JSON object, keeping the mapping type for typed callers."""
        return {self.redact(key): self.redact_value(item) for key, item in value.items()}
