# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Words in a note or a revision request, mapped onto recipe tags.

The words come from ``data/recipes/tags.yaml`` through the generated vocabulary, so the
model only copies the note's words and this mapping decides what they mean, as the knowledge
graph does for allergies. A word matches whole, in singular or plural, with hyphens read as
spaces: "stir-fries" finds "stir fries" and "Soups" finds "soup".
"""

import re
from typing import Final

from nutricart.domain.vocabulary import RECIPE_TAG_WORDS, RecipeTag
from nutricart.kg.loader import term_key

_PATTERNS: Final = tuple(
    (re.compile(rf"\b{re.escape(word)}(?:e?s)?\b"), tags) for word, tags in RECIPE_TAG_WORDS.items()
)


def tags_in(text: str) -> frozenset[RecipeTag]:
    """Every tag a word of ``text`` stands for; empty when none does."""
    key = term_key(text)
    return frozenset(tag for pattern, tags in _PATTERNS if pattern.search(key) for tag in tags)
