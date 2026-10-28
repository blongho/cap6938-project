# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The naive linker: a knowledge-graph ingredient to a FoodData Central food, by words alone.

It searches FoodData Central for the ingredient's name and scores each hit's description.
A hit must contain every word of the name, or it is not a candidate. Among candidates the
score rewards:

* a description that leads with the name (FoodData Central writes "Bananas, raw" and
  "Spices, pepper, black", so the head is the shortest run of leading segments that holds the
  name);
* few words beyond the name;
* the raw form, because recipe quantities are weighed before cooking, or the canned form when
  the recipes measure the ingredient in cans.

Cooked, frozen, dried and similar forms are penalized unless the name asks for them.
Candidates are ranked by data type first, in the configured order, because SR Legacy foods
carry the household portions recipes need and Foundation foods rarely do; then by score, then
by FoodData Central's own order. The hybrid linker that replaces this one adds dense
similarity; both are scored against the same gold links.
"""

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Final

from nutricart.domain.models import FdcDataType, FoodCandidate
from nutricart.ports.nutrients import NutrientSource

_WORD: Final = re.compile(r"[a-z]+")
_PARENTHESES: Final = re.compile(r"\([^)]*\)")
# Words that say nothing about which food it is, including FoodData Central's category heads
# ("Spices, cinnamon, ground"; "Nuts, almonds").
_STOP: Final = frozenset(
    {
        "and", "or", "with", "without", "of", "in", "as", "to", "ns", "all", "whole", "fresh",
        "type", "variety", "regular", "mature", "seed", "include", "includes", "usda", "food",
        "spice", "nut",
    }
)  # fmt: skip
_RAW_FORMS: Final = frozenset({"raw", "uncooked"})
_CANNED_FORMS: Final = frozenset({"canned", "drained"})
# Forms a recipe ingredient is not, unless its name says so: cooked or processed forms, and
# special-purpose variants of the plain food.
_PENALIZED: Final = frozenset(
    {
        "cooked", "boiled", "roasted", "fried", "baked", "braised", "grilled", "stewed",
        "steamed", "microwaved", "frozen", "dried", "dehydrated", "powder", "babyfood",
        "infant", "imitation", "toasted", "scrambled", "poached", "pickled", "candied",
        "restaurant", "meatless", "substitute", "reduced", "free", "lite", "light",
        "cubed", "condensed", "concentrate", "mix",
    }
)  # fmt: skip
_HEAD_WEIGHT: Final = 0.5
# A description without the preferred form keeps this share of its score.
_OTHER_FORM: Final = 0.8
_FORM_PENALTY: Final = 0.45
_EXTRA_WORDS_HALVING: Final = 3.0


def stem(word: str) -> str:
    """A crude singular, enough to match "Bananas" with "banana" and "Peppers" with "pepper"."""
    if len(word) > 4 and word.endswith("ies"):
        return f"{word[:-3]}y"
    if len(word) > 4 and word.endswith(("oes", "ches", "shes", "sses", "xes")):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us")):
        return word[:-1]
    return word


def words(text: str) -> tuple[str, ...]:
    """The stemmed words of ``text``, in order."""
    return tuple(stem(word) for word in _WORD.findall(text.lower()))


@dataclass(frozen=True, slots=True)
class ScoredCandidate:
    """A search hit that contains the whole name, with its score."""

    candidate: FoodCandidate
    score: float
    query: str


def score(
    name: str,
    description: str,
    *,
    canned: bool,
    head_weight: float = _HEAD_WEIGHT,
    extra_words_halving: float = _EXTRA_WORDS_HALVING,
) -> float | None:
    """Score how well ``description`` names the ingredient ``name``, from 0 to 1.

    Args:
        name: The ingredient's name.
        description: A food or product description.
        canned: Prefer the canned form over the raw one.
        head_weight: Weight of the description leading with the name; the rest of the match
            is specificity. Store products name the food last, so product matching sets 0.
        extra_words_halving: How many words beyond the name halve the specificity.

    Returns:
        The score, or ``None`` when the description lacks a word of the name.
    """
    wanted = frozenset(words(name)) - _STOP
    if not wanted:
        return None
    every = frozenset(words(description))
    if not wanted <= every:
        return None
    segments = [frozenset(words(part)) for part in _PARENTHESES.sub(" ", description).split(",")]
    in_segments = wanted & frozenset().union(*segments)
    head = 0.0
    if in_segments:
        prefix: set[str] = set()
        for segment in segments:
            prefix |= segment - _STOP
            if in_segments <= prefix:
                break
        head = len(in_segments) / len(prefix)
    extra = every - wanted - _STOP - _RAW_FORMS - _CANNED_FORMS - _PENALIZED
    specificity = 1.0 / (1.0 + len(extra) / extra_words_halving)
    match = head_weight * head + (1.0 - head_weight) * specificity
    return adjusted(match, name, description, canned=canned)


def adjusted(match: float, name: str, description: str, *, canned: bool) -> float:
    """A match score adjusted for the food's form, never below 0.

    A description in the preferred form (raw, or canned when the recipes measure in cans)
    keeps the whole score, another form a share of it, and each cooked or processed word the
    name does not contain costs a fixed penalty.
    """
    wanted = frozenset(words(name))
    every = frozenset(words(description))
    preferred = _CANNED_FORMS if canned else _RAW_FORMS
    penalized = (every & _PENALIZED) - wanted
    form = 1.0 if every & preferred else _OTHER_FORM
    return max(0.0, match * form - _FORM_PENALTY * len(penalized))


class Linker:
    """Links one ingredient at a time through a :class:`NutrientSource`."""

    def __init__(
        self,
        source: NutrientSource,
        *,
        data_types: Sequence[FdcDataType],
        search_limit: int,
        min_score: float,
    ) -> None:
        """Create the linker.

        Args:
            source: Where to search, usually the managed FoodData Central source.
            data_types: Data types to search, most preferred first; also the tie-break.
            search_limit: Hits fetched per query.
            min_score: Lowest score kept as a candidate.
        """
        self._source = source
        self._data_types = tuple(data_types)
        self._limit = search_limit
        self._min_score = min_score

    def candidates(self, names: Iterable[str], *, canned: bool) -> tuple[ScoredCandidate, ...]:
        """Ranked candidates for the first name that yields any: by data type, then score.

        ``names`` is the ingredient's label followed by its aliases. Later names are searched
        only when earlier ones find no candidate, so an alias cannot outvote the label.
        """
        for name in names:
            result = self._source.search(name, limit=self._limit, data_types=self._data_types)
            ranked: list[tuple[int, float, int, ScoredCandidate]] = []
            for rank, hit in enumerate(result.candidates):
                if hit.data_type not in self._data_types:
                    continue
                value = score(name, hit.description, canned=canned)
                if value is None or value < self._min_score:
                    continue
                preference = self._data_types.index(hit.data_type)
                ranked.append((preference, -value, rank, ScoredCandidate(hit, value, name)))
            if ranked:
                ranked.sort(key=lambda item: item[:3])
                return tuple(item[3] for item in ranked)
        return ()
