# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Precomputes the hybrid linker's semantic scores from the recorded FoodData Central searches.

Every recorded search pairs a query with its hits. Each query and each hit description is
embedded once with the pinned sentence model, and the cosine of every pair is written to
``data/nutrition/similarity.jsonl``. Building the nutrient table then reads the file and
never runs a model. Run it through ``uv run nox -s index`` after recording nutrients; a test
fails when a recorded hit has no similarity.
"""

import argparse
import json
import sys
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Final

import numpy as np

from nutricart.domain.models import FoodSearchResult
from nutricart.nutrition.hybrid import SIMILARITY_FILE, render_similarity
from nutricart.ports.embeddings import Embedder

# Relative to the fixtures directory.
SEARCHES_DIR: Final = Path("nutrients.search")


def recorded_pairs(fixtures_dir: Path) -> Iterator[tuple[str, str]]:
    """Every (query, hit description) pair in the recorded searches."""
    for path in sorted((fixtures_dir / SEARCHES_DIR).glob("*.json")):
        payload = json.loads(path.read_text(encoding="utf-8"))
        result = FoodSearchResult.model_validate(payload["response"])
        for hit in result.candidates:
            yield result.query, hit.description


def similarities(
    pairs: Sequence[tuple[str, str]], embedder: Embedder
) -> dict[tuple[str, str], float]:
    """The cosine of each pair; every distinct text is embedded once."""
    texts = sorted({text for pair in pairs for text in pair})
    vectors = embedder.embed(texts)
    row = {text: index for index, text in enumerate(texts)}
    return {
        (query, description): float(np.dot(vectors[row[query]], vectors[row[description]]))
        for query, description in pairs
    }


def main(argv: Sequence[str] | None = None) -> int:  # pragma: no cover - downloads the model
    """Embed the recorded searches and write the similarity file."""
    from nutricart.adapters.embeddings.fastembed import create
    from nutricart.config import load_settings

    argparse.ArgumentParser(
        prog="python -m nutricart.nutrition.similarity", description=__doc__
    ).parse_args(argv)
    settings = load_settings(mode="offline")
    pairs = sorted(set(recorded_pairs(settings.resolve(settings.paths.fixtures_dir))))
    scores = similarities(pairs, create(settings))
    path = settings.resolve(settings.paths.data_dir) / SIMILARITY_FILE
    path.write_text(render_similarity(scores), encoding="utf-8")
    sys.stdout.write(f"wrote {len(scores)} similarities to {path}\n")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
