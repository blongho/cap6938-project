# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""JSON Lines files validated row by row against the shared models.

An error names the file and line, never the row's content, because rows can hold text that
should not be echoed into logs.
"""

from pathlib import Path
from typing import Final

from pydantic import BaseModel, ValidationError

from nutricart.domain.errors import ConfigError, validation_messages

_INVALID: Final = "A data file is invalid. Each entry in errors names a file and line."


def read_jsonl[RowT: BaseModel](path: Path, model: type[RowT]) -> tuple[RowT, ...]:
    """Read and validate one JSON Lines file. Blank lines are skipped.

    Raises:
        ConfigError: The file is missing or a row is invalid.
    """
    if not path.is_file():
        raise ConfigError(_INVALID, errors={path.name: ["The file does not exist."]})
    rows: list[RowT] = []
    errors: dict[str, list[str]] = {}
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            rows.append(model.model_validate_json(line))
        except ValidationError as exc:
            errors.update(validation_messages(exc, prefix=f"{path.name}:{number}: ", whole="row"))
    if errors:
        raise ConfigError(_INVALID, errors=errors)
    return tuple(rows)
