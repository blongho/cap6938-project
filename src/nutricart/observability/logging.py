# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Structured JSON logs with request and run correlation and redaction built in.

Callers attach structured context with ``extra={"fields": {...}}``. Never log an intake
note's text: log its hash.
"""

import json
import logging
import sys
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Final

from pydantic import JsonValue

from nutricart.observability.context import current_request_id, current_run_id
from nutricart.observability.redaction import Redactor

_CORE_KEYS: Final = frozenset({"ts", "level", "logger", "message", "request_id", "run_id"})
_HANDLER_MARK: Final = "_nutricart_handler"


class JsonFormatter(logging.Formatter):
    """One JSON object per line, redacted before serialization so the JSON stays valid."""

    def __init__(self, *, redactor: Redactor, static_fields: Mapping[str, str]) -> None:
        """Create the formatter.

        Args:
            redactor: Applied to every string in the record.
            static_fields: Added to every line, such as the service name and mode.
        """
        super().__init__()
        self._redactor = redactor
        self._static = dict(static_fields)

    def format(self, record: logging.LogRecord) -> str:
        """Render one record."""
        payload: dict[str, JsonValue] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            **self._static,
            "request_id": current_request_id(),
            "run_id": current_run_id(),
        }
        fields = getattr(record, "fields", None)
        if isinstance(fields, Mapping):
            for key, value in fields.items():
                if key not in _CORE_KEYS:
                    payload[str(key)] = value if _is_json(value) else str(value)
        if record.exc_info and record.exc_info[0] is not None:
            payload["exc_type"] = record.exc_info[0].__name__
            payload["exc"] = self.formatException(record.exc_info)
        cleaned = {key: value for key, value in payload.items() if value is not None}
        return json.dumps(self._redactor.redact_mapping(cleaned), ensure_ascii=False)


def _is_json(value: object) -> bool:
    return value is None or isinstance(value, str | int | float | bool | list | dict)


def configure_logging(level: str, *, redactor: Redactor, static_fields: Mapping[str, str]) -> None:
    """Install the JSON handler on the root logger, replacing one installed earlier.

    Idempotent, so an entry point can call it once at startup without duplicating output.
    """
    root = logging.getLogger()
    for handler in [h for h in root.handlers if getattr(h, _HANDLER_MARK, False)]:
        root.removeHandler(handler)
    handler = logging.StreamHandler(sys.stderr)
    setattr(handler, _HANDLER_MARK, True)
    handler.setFormatter(JsonFormatter(redactor=redactor, static_fields=static_fields))
    root.addHandler(handler)
    root.setLevel(level)
