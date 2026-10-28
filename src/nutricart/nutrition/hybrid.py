# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The hybrid linker (build step 10): words, meaning and data type, weighed together.

The naive linker keeps a hit only when its description holds every word of the name, so
"cracker crumbs" never finds "Crackers, standard snack-type" and "saleratus" style names find
nothing. The hybrid linker scores every hit of the search as

    lexical_weight · lexical + semantic_weight · semantic + prior_weight · prior

* **lexical:** rapidfuzz's token-set ratio between the name and the description's leading
  segments, times the naive linker's form preference (raw, or canned for canned measures)
  and minus its penalty for cooked or processed forms the name does not ask for;
* **semantic:** the cosine of the name's and the description's sentence embeddings, which
  ``nox -s index`` precomputes into ``data/nutrition/similarity.jsonl`` from the recorded
  searches, so building the table never runs a model;
* **prior:** the configured preference for the hit's data type.

Hits are ranked by score, then by FoodData Central's order. The weights are tuned on the dev
gold links only (ADR-047).

:class:`CascadeLinker` is what builds the table: the naive linker first, and the hybrid one
only for an ingredient the naive linker finds nothing for. On the dev gold links it ties the
naive linker at rank 1, beats both at rank 5 and leaves nothing unlinked, and it keeps every
link the project library already had.
"""

import json
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Final

from rapidfuzz import fuzz

from nutricart.config import HybridLinkerSettings
from nutricart.domain.errors import ConfigError
from nutricart.domain.models import FdcDataType
from nutricart.nutrition.linker import Linker, ScoredCandidate, adjusted, words
from nutricart.ports.nutrients import NutrientSource

# Relative to the data directory.
SIMILARITY_FILE: Final = Path("nutrition/similarity.jsonl")
_MISSING: Final = (
    "A search hit has no precomputed similarity. Run `uv run nox -s index` after recording."
)
_HEAD_SEGMENTS: Final = 2
_PERCENT: Final = 100.0

Similarity = Mapping[tuple[str, str], float]


def lexical(name: str, description: str, *, canned: bool) -> float:
    """How well the description's words name the ingredient, with the form preference."""
    head = ",".join(description.split(",")[:_HEAD_SEGMENTS])
    ratio = fuzz.token_set_ratio(" ".join(words(name)), " ".join(words(head))) / _PERCENT
    return adjusted(ratio, name, description, canned=canned)


class HybridLinker:
    """Links one ingredient at a time through a :class:`NutrientSource`."""

    def __init__(
        self,
        source: NutrientSource,
        *,
        data_types: Sequence[FdcDataType],
        search_limit: int,
        settings: HybridLinkerSettings,
        similarity: Similarity,
    ) -> None:
        """Create the linker.

        Args:
            source: Where to search, usually the managed FoodData Central source.
            data_types: Data types to search.
            search_limit: Hits fetched per query.
            settings: Weights, data-type priors and the lowest score kept.
            similarity: Cosine by (query, description), from the similarity file.
        """
        self._source = source
        self._data_types = tuple(data_types)
        self._limit = search_limit
        self._settings = settings
        self._similarity = similarity

    def candidates(self, names: Iterable[str], *, canned: bool) -> tuple[ScoredCandidate, ...]:
        """Ranked candidates for the first name that yields any.

        Raises:
            ConfigError: A hit has no precomputed similarity.
        """
        settings = self._settings
        for name in names:
            result = self._source.search(name, limit=self._limit, data_types=self._data_types)
            ranked: list[tuple[float, int, ScoredCandidate]] = []
            for rank, hit in enumerate(result.candidates):
                if hit.data_type not in self._data_types:
                    continue
                semantic = self._similarity.get((name, hit.description))
                if semantic is None:
                    raise ConfigError(_MISSING, errors={name: [hit.description]})
                value = (
                    settings.lexical_weight * lexical(name, hit.description, canned=canned)
                    + settings.semantic_weight * semantic
                    + settings.prior_weight * settings.data_type_priors.get(hit.data_type, 0.0)
                )
                if value >= settings.min_score:
                    ranked.append((-value, rank, ScoredCandidate(hit, value, name)))
            if ranked:
                ranked.sort(key=lambda item: item[:2])
                return tuple(item[2] for item in ranked)
        return ()


class CascadeLinker:
    """The naive linker, then the hybrid one when the naive linker finds no candidate."""

    def __init__(self, naive: Linker, hybrid: HybridLinker) -> None:
        """Create the cascade from its two linkers."""
        self._naive = naive
        self._hybrid = hybrid

    def candidates(self, names: Iterable[str], *, canned: bool) -> tuple[ScoredCandidate, ...]:
        """The naive linker's candidates, or the hybrid linker's when there are none."""
        tried = tuple(names)
        return self._naive.candidates(tried, canned=canned) or self._hybrid.candidates(
            tried, canned=canned
        )


def load_similarity(path: Path) -> dict[tuple[str, str], float]:
    """Read the similarity file; a missing file means no similarities yet."""
    if not path.is_file():
        return {}
    pairs: dict[tuple[str, str], float] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            pairs[(str(row["query"]), str(row["description"]))] = float(row["cosine"])
    return pairs


def render_similarity(pairs: Mapping[tuple[str, str], float]) -> str:
    """The similarity file: one pair per line, sorted, cosines to four places."""
    return "".join(
        json.dumps(
            {
                "query": query,
                "description": description,
                "cosine": round(pairs[(query, description)], 4),
            },
            ensure_ascii=False,
            sort_keys=True,
        )
        + "\n"
        for query, description in sorted(pairs)
    )
