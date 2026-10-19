# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The benchmark files: synthetic intake notes and the gold annotations that score them.

Rows are validated by the shared models as they load, and an error names the file and line,
never the row's content.
"""

from collections.abc import Mapping
from pathlib import Path
from typing import Final

from nutricart.domain.models import BenchmarkNote, GoldProfile, Split
from nutricart.jsonl import read_jsonl

BENCHMARK_DIR: Final = Path("benchmark")
NOTES_FILE: Final = "notes.jsonl"
GOLD_PROFILES_FILE: Final = "gold_profiles.jsonl"


def load_notes(data_dir: Path, split: Split | None = None) -> tuple[BenchmarkNote, ...]:
    """The benchmark notes, optionally only one split, in file order."""
    notes = read_jsonl(data_dir / BENCHMARK_DIR / NOTES_FILE, BenchmarkNote)
    return tuple(note for note in notes if split is None or note.split == split)


def load_gold_profiles(data_dir: Path) -> Mapping[str, GoldProfile]:
    """Gold profiles keyed by note id."""
    gold = read_jsonl(data_dir / BENCHMARK_DIR / GOLD_PROFILES_FILE, GoldProfile)
    return {row.note_id: row for row in gold}
