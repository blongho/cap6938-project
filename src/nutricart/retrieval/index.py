# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The committed recipe index: one vector per recipe, and one per diet and meal-slot query.

A planning query depends only on the client's diet and the meal slot, so every query the
planner can ask is embedded here, next to the recipes. Planning then never runs the model,
online or offline, and an offline plan uses exactly the vectors an online one does.

Build it with ``uv run nox -s index``, which downloads the pinned model on first use::

    data/index/recipes.npy      float32 matrix, one L2-normalized row per recipe
    data/index/queries.jsonl    the query text and vector for each diet and meal slot
    data/index/manifest.json    model, revision, recipe ids in row order, and hashes

A test compares the manifest's hash of ``recipes.jsonl`` with the current file, so a recipe
change without a rebuild fails CI. It compares hashes, not vectors, because floating-point
results differ slightly between CPUs.
"""

import argparse
import hashlib
import io
import json
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, get_args

import numpy as np
from numpy.typing import NDArray

from nutricart.config import EmbeddingSettings
from nutricart.domain.errors import ConfigError
from nutricart.domain.models import IndexedQuery, IndexManifest, MealType, Recipe
from nutricart.domain.vocabulary import DIET_LABELS, DIETS
from nutricart.jsonl import read_jsonl
from nutricart.ports.embeddings import Embedder

VECTORS_FILE: Final = "recipes.npy"
QUERIES_FILE: Final = "queries.jsonl"
MANIFEST_FILE: Final = "manifest.json"
_DIGITS: Final = 6
_STALE: Final = "The recipe index is missing or out of date. Rebuild it with `uv run nox -s index`."


def recipe_document(recipe: Recipe) -> str:
    """The text embedded for a recipe: title, meals, ingredients and tags."""
    meals = ", ".join(sorted(recipe.meal_types))
    ingredients = ", ".join(line.name for line in recipe.ingredients)
    text = f"{recipe.title}. Meal: {meals}. Ingredients: {ingredients}."
    return f"{text} Tags: {', '.join(sorted(recipe.tags))}." if recipe.tags else text


def slot_query(diet_label: str, slot: str) -> str:
    """The planning query for one diet and meal slot, without the model's prefix."""
    return f"{slot.capitalize()} recipe suited to the {diet_label.lower()} diet"


def query_text(settings: EmbeddingSettings, diet_label: str, slot: str) -> str:
    """The planning query as embedded, with the model's retrieval prefix."""
    query = slot_query(diet_label, slot)
    return f"{settings.query_prefix} {query}" if settings.query_prefix else query


@dataclass(frozen=True, slots=True)
class RecipeIndex:
    """The loaded index."""

    manifest: IndexManifest
    vectors: NDArray[np.float32]
    queries: Mapping[str, NDArray[np.float32]]

    @property
    def rows(self) -> Mapping[str, int]:
        """Row of each recipe in ``vectors``."""
        return {recipe_id: row for row, recipe_id in enumerate(self.manifest.recipe_ids)}

    def query_vector(self, text: str) -> NDArray[np.float32]:
        """The precomputed vector of a query.

        Raises:
            ConfigError: The query is not in the index.
        """
        vector = self.queries.get(text)
        if vector is None:
            raise ConfigError(_STALE, errors={"query": ["This query is not in the index."]})
        return vector


def sha256(data: bytes) -> str:
    """Hex SHA-256 of ``data``."""
    return hashlib.sha256(data).hexdigest()


def build_index(
    recipes: Sequence[Recipe],
    recipes_bytes: bytes,
    embedder: Embedder,
    settings: EmbeddingSettings,
) -> tuple[NDArray[np.float32], tuple[IndexedQuery, ...], IndexManifest]:
    """Embed every recipe and every diet and meal-slot query."""
    vectors = embedder.embed([recipe_document(recipe) for recipe in recipes]).astype(np.float32)
    pairs = [(diet, slot) for diet in DIETS for slot in get_args(MealType)]
    texts = [query_text(settings, DIET_LABELS[diet], slot) for diet, slot in pairs]
    query_vectors = embedder.embed(texts)
    queries = tuple(
        IndexedQuery(
            diet=diet,
            slot=slot,
            text=text,
            vector=tuple(round(float(value), _DIGITS) for value in vector),
        )
        for (diet, slot), text, vector in zip(pairs, texts, query_vectors, strict=True)
    )
    manifest = IndexManifest(
        model=embedder.name,
        repository=settings.repository,
        revision=settings.revision,
        dimension=int(vectors.shape[1]),
        recipes_sha256=sha256(recipes_bytes),
        vectors_sha256=sha256(_npy_bytes(vectors)),
        recipe_ids=tuple(recipe.id for recipe in recipes),
    )
    return vectors, queries, manifest


def write_index(
    directory: Path,
    vectors: NDArray[np.float32],
    queries: Iterable[IndexedQuery],
    manifest: IndexManifest,
) -> None:
    """Write the three index files."""
    directory.mkdir(parents=True, exist_ok=True)
    (directory / VECTORS_FILE).write_bytes(_npy_bytes(vectors))
    (directory / QUERIES_FILE).write_text(
        "".join(
            json.dumps(query.model_dump(mode="json"), separators=(",", ":")) + "\n"
            for query in queries
        ),
        encoding="utf-8",
        newline="\n",
    )
    (directory / MANIFEST_FILE).write_text(
        json.dumps(manifest.model_dump(mode="json"), indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def load_index(directory: Path) -> RecipeIndex:
    """Read the index, checking that the vectors are the ones the manifest describes.

    Raises:
        ConfigError: A file is missing, or the vectors do not match the manifest.
    """
    try:
        manifest = IndexManifest.model_validate_json(
            (directory / MANIFEST_FILE).read_text(encoding="utf-8")
        )
        raw = (directory / VECTORS_FILE).read_bytes()
    except OSError:
        raise ConfigError(_STALE, errors={"index": ["A file of the index is missing."]}) from None
    vectors: NDArray[np.float32] = np.load(io.BytesIO(raw), allow_pickle=False)
    if sha256(raw) != manifest.vectors_sha256 or vectors.shape != (
        len(manifest.recipe_ids),
        manifest.dimension,
    ):
        raise ConfigError(_STALE, errors={"index": ["The vectors do not match the manifest."]})
    queries = {
        query.text: np.asarray(query.vector, dtype=np.float32)
        for query in read_jsonl(directory / QUERIES_FILE, IndexedQuery)
    }
    return RecipeIndex(manifest=manifest, vectors=vectors, queries=queries)


def _npy_bytes(vectors: NDArray[np.float32]) -> bytes:
    buffer = io.BytesIO()
    np.save(buffer, vectors.astype(np.float32), allow_pickle=False)
    return buffer.getvalue()


def main(argv: Sequence[str] | None = None) -> int:  # pragma: no cover - downloads the model
    """Build and write the index from the normalized recipes."""
    from nutricart.adapters.embeddings.fastembed import create
    from nutricart.config import load_settings
    from nutricart.recipes.library import RECIPES_FILE, load_recipes

    argparse.ArgumentParser(
        prog="python -m nutricart.retrieval.index", description=__doc__
    ).parse_args(argv)
    settings = load_settings(mode="offline")
    recipes_path = settings.resolve(settings.paths.data_dir) / RECIPES_FILE
    recipes = load_recipes(recipes_path)
    vectors, queries, manifest = build_index(
        recipes, recipes_path.read_bytes(), create(settings), settings.embeddings
    )
    directory = settings.resolve(settings.paths.index_dir)
    write_index(directory, vectors, queries, manifest)
    sys.stdout.write(
        f"indexed {len(recipes)} recipes and {len(queries)} queries "
        f"({manifest.dimension} dimensions) into {directory}\n"
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
