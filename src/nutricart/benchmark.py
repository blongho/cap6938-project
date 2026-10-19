# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The benchmark files: synthetic intake notes and the gold annotations that score them.

Rows are validated by the shared models as they load, and an error names the file and line,
never the row's content.
"""

from collections.abc import Mapping
from pathlib import Path
from typing import Final

from pydantic import BaseModel, ValidationError

from nutricart.domain.errors import ConfigError, validation_messages
from nutricart.domain.models import BenchmarkNote, GoldProfile, Split

BENCHMARK_DIR: Final = Path("benchmark")
NOTES_FILE: Final = "notes.jsonl"
GOLD_PROFILES_FILE: Final = "gold_profiles.jsonl"
_INVALID: Final = "A benchmark file is invalid. Each entry in errors names a file and line."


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


def load_notes(data_dir: Path, split: Split | None = None) -> tuple[BenchmarkNote, ...]:
    """The benchmark notes, optionally only one split, in file order."""
    notes = read_jsonl(data_dir / BENCHMARK_DIR / NOTES_FILE, BenchmarkNote)
    return tuple(note for note in notes if split is None or note.split == split)


def load_gold_profiles(data_dir: Path) -> Mapping[str, GoldProfile]:
    """Gold profiles keyed by note id."""
    gold = read_jsonl(data_dir / BENCHMARK_DIR / GOLD_PROFILES_FILE, GoldProfile)
    return {row.note_id: row for row in gold}
