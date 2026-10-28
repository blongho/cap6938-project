# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The benchmark files: synthetic intake notes and the gold annotations that score them.

Rows are validated by the shared models as they load, and an error names the file and line,
never the row's content. ``data/benchmark/DATA_CARD.md`` describes how each file was made.
"""

from collections.abc import Mapping
from pathlib import Path
from typing import Final

from nutricart.domain.models import (
    BenchmarkNote,
    GoldLink,
    GoldList,
    GoldProfile,
    HiddenAllergenCase,
    LibraryName,
    RelevanceJudgments,
    ScriptedConversation,
    Split,
)
from nutricart.jsonl import read_jsonl

BENCHMARK_DIR: Final = Path("benchmark")
NOTES_FILE: Final = "notes.jsonl"
GOLD_PROFILES_FILE: Final = "gold_profiles.jsonl"
HIDDEN_ALLERGENS_FILE: Final = "hidden_allergens.jsonl"
GOLD_FDC_FILE: Final = "gold_fdc.jsonl"
GOLD_LISTS_FILE: Final = "gold_lists.jsonl"
RELEVANCE_FILE: Final = "relevance.jsonl"
ARCHIVE_RELEVANCE_FILE: Final = "relevance_archive.jsonl"
RELEVANCE_FILES: Final[Mapping[LibraryName, str]] = {
    "project": RELEVANCE_FILE,
    "archive": ARCHIVE_RELEVANCE_FILE,
}
CONVERSATIONS_FILE: Final = "conversations.jsonl"


def load_notes(data_dir: Path, split: Split | None = None) -> tuple[BenchmarkNote, ...]:
    """The benchmark notes, optionally only one split, in file order."""
    notes = read_jsonl(data_dir / BENCHMARK_DIR / NOTES_FILE, BenchmarkNote)
    return tuple(note for note in notes if split is None or note.split == split)


def load_gold_profiles(data_dir: Path) -> Mapping[str, GoldProfile]:
    """Gold profiles keyed by note id."""
    gold = read_jsonl(data_dir / BENCHMARK_DIR / GOLD_PROFILES_FILE, GoldProfile)
    return {row.note_id: row for row in gold}


def load_hidden_allergens(data_dir: Path) -> tuple[HiddenAllergenCase, ...]:
    """Ingredient names and the allergen classes they really contain, in file order."""
    return read_jsonl(data_dir / BENCHMARK_DIR / HIDDEN_ALLERGENS_FILE, HiddenAllergenCase)


def load_gold_links(data_dir: Path) -> Mapping[str, GoldLink]:
    """Gold FoodData Central links keyed by knowledge-graph ingredient."""
    gold = read_jsonl(data_dir / BENCHMARK_DIR / GOLD_FDC_FILE, GoldLink)
    return {row.kg_id: row for row in gold}


def load_gold_lists(data_dir: Path) -> tuple[GoldList, ...]:
    """Fixed weeks and the ingredient totals their shopping lists must cover."""
    return read_jsonl(data_dir / BENCHMARK_DIR / GOLD_LISTS_FILE, GoldList)


def load_relevance(
    data_dir: Path, library: LibraryName = "project"
) -> tuple[RelevanceJudgments, ...]:
    """Graded relevance of one library's recipes for one meal type of each judged note."""
    return read_jsonl(data_dir / BENCHMARK_DIR / RELEVANCE_FILES[library], RelevanceJudgments)


def load_conversations(data_dir: Path) -> tuple[ScriptedConversation, ...]:
    """Scripted revision conversations with hidden dislikes and gold final states."""
    return read_jsonl(data_dir / BENCHMARK_DIR / CONVERSATIONS_FILE, ScriptedConversation)
