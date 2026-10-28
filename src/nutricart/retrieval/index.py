# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The committed recipe index: recipe vectors, planning queries and cross-encoder scores.

A planning query depends only on the meal slot and either the client's diet or one of the
client's preferences, all closed vocabularies. Every query the planner can ask is therefore
embedded here, next to the recipes, and a cross-encoder scores every query against every
recipe. Planning never runs a model, online or offline, and an offline plan uses exactly the
numbers an online one does.

Build it with ``uv run nox -s index``, which downloads the pinned models on first use::

    data/index/recipes.npy      float32 matrix, one L2-normalized row per recipe
    data/index/queries.jsonl    each diet and preference query's text and vector, per slot
    data/index/relevance.npy    float32 matrix, the cross-encoder's score of each query row
                                against each recipe row, squashed into [0, 1]
    data/index/manifest.json    models, revisions, recipe ids in row order, and hashes

The archive library's index has the same files under ``data/index/archive/``
(``--library archive``).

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
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final, get_args

import numpy as np
from numpy.typing import NDArray

from nutricart.config import EmbeddingSettings, RerankSettings
from nutricart.domain.errors import ConfigError
from nutricart.domain.models import (
    CrossEncoderManifest,
    IndexedQuery,
    IndexManifest,
    MealType,
    Recipe,
)
from nutricart.domain.vocabulary import (
    DIET_LABELS,
    DIETS,
    RECIPE_TAG_LABELS,
    RECIPE_TAG_WORDS,
    RECIPE_TAGS,
    Diet,
    RecipeTag,
)
from nutricart.jsonl import read_jsonl
from nutricart.ports.embeddings import Embedder, PairScorer

VECTORS_FILE: Final = "recipes.npy"
QUERIES_FILE: Final = "queries.jsonl"
RELEVANCE_FILE: Final = "relevance.npy"
MANIFEST_FILE: Final = "manifest.json"
# Tags a note or request can name; a tag without words is never a preference.
PREFERENCE_TAGS: Final[tuple[RecipeTag, ...]] = tuple(
    tag for tag in RECIPE_TAGS if any(tag in tags for tags in RECIPE_TAG_WORDS.values())
)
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


def preference_query(tag_label: str, slot: str) -> str:
    """The query for one preference and meal slot, such as "Mexican dinner recipe"."""
    return f"{tag_label} {slot} recipe"


def query_text(settings: EmbeddingSettings, diet_label: str, slot: str) -> str:
    """The planning query as embedded, with the model's retrieval prefix."""
    return _prefixed(settings, slot_query(diet_label, slot))


def preference_text(settings: EmbeddingSettings, tag: RecipeTag, slot: str) -> str:
    """A preference query as embedded, with the model's retrieval prefix."""
    return _prefixed(settings, preference_query(RECIPE_TAG_LABELS[tag], slot))


def planning_queries(
    settings: EmbeddingSettings,
) -> tuple[tuple[MealType, Diet | None, RecipeTag | None, str, str], ...]:
    """Every query planning can ask: slot, diet or tag, the plain text and the embedded text.

    Diet queries come first, then preference queries, each in vocabulary order.
    """
    slots: tuple[MealType, ...] = get_args(MealType)
    by_diet = [
        (slot, diet, None, slot_query(DIET_LABELS[diet], slot)) for diet in DIETS for slot in slots
    ]
    by_tag = [
        (slot, None, tag, preference_query(RECIPE_TAG_LABELS[tag], slot))
        for tag in PREFERENCE_TAGS
        for slot in slots
    ]
    return tuple(
        (slot, diet, tag, plain, _prefixed(settings, plain))
        for slot, diet, tag, plain in (*by_diet, *by_tag)
    )


def _prefixed(settings: EmbeddingSettings, query: str) -> str:
    return f"{settings.query_prefix} {query}" if settings.query_prefix else query


@dataclass(frozen=True, slots=True)
class RecipeIndex:
    """The loaded index.

    ``relevance`` maps a query's text to the cross-encoder's score of each recipe row; it is
    empty when the index was built without a cross-encoder.
    """

    manifest: IndexManifest
    vectors: NDArray[np.float32]
    queries: Mapping[str, NDArray[np.float32]]
    relevance: Mapping[str, NDArray[np.float32]] = field(default_factory=dict)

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
    *,
    scorer: PairScorer | None = None,
    rerank: RerankSettings | None = None,
) -> tuple[
    NDArray[np.float32], tuple[IndexedQuery, ...], IndexManifest, NDArray[np.float32] | None
]:
    """Embed every recipe and planning query, and score each pair when given a scorer.

    Returns:
        The recipe vectors, the queries, the manifest, and the relevance matrix (one row per
        query, one column per recipe) or ``None`` without a scorer.
    """
    documents = [recipe_document(recipe) for recipe in recipes]
    vectors = embedder.embed(documents).astype(np.float32)
    planned = planning_queries(settings)
    query_vectors = embedder.embed([text for *_, text in planned])
    queries = tuple(
        IndexedQuery(
            slot=slot,
            diet=diet,
            tag=tag,
            text=text,
            vector=tuple(round(float(value), _DIGITS) for value in vector),
        )
        for (slot, diet, tag, _, text), vector in zip(planned, query_vectors, strict=True)
    )
    relevance: NDArray[np.float32] | None = None
    cross_encoder: CrossEncoderManifest | None = None
    if scorer is not None and rerank is not None:
        # The cross-encoder reads the plain query: the prefix is an instruction to the
        # embedding model only. Logits become probabilities, so scores share one scale.
        logits = np.stack([scorer.score(plain, documents) for _, _, _, plain, _ in planned])
        squashed = 1.0 / (1.0 + np.exp(-logits.astype(np.float64)))
        relevance = np.round(squashed, _DIGITS).astype(np.float32)
        cross_encoder = CrossEncoderManifest(
            model=scorer.name,
            repository=rerank.repository,
            revision=rerank.revision,
            relevance_sha256=sha256(_npy_bytes(relevance)),
        )
    manifest = IndexManifest(
        model=embedder.name,
        repository=settings.repository,
        revision=settings.revision,
        dimension=int(vectors.shape[1]),
        recipes_sha256=sha256(recipes_bytes),
        vectors_sha256=sha256(_npy_bytes(vectors)),
        recipe_ids=tuple(recipe.id for recipe in recipes),
        cross_encoder=cross_encoder,
    )
    return vectors, queries, manifest, relevance


def write_index(
    directory: Path,
    vectors: NDArray[np.float32],
    queries: Iterable[IndexedQuery],
    manifest: IndexManifest,
    relevance: NDArray[np.float32] | None = None,
) -> None:
    """Write the index files; the relevance matrix only when there is one."""
    directory.mkdir(parents=True, exist_ok=True)
    (directory / VECTORS_FILE).write_bytes(_npy_bytes(vectors))
    if relevance is not None:
        (directory / RELEVANCE_FILE).write_bytes(_npy_bytes(relevance))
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
    entries = read_jsonl(directory / QUERIES_FILE, IndexedQuery)
    queries = {query.text: np.asarray(query.vector, dtype=np.float32) for query in entries}
    relevance: dict[str, NDArray[np.float32]] = {}
    if (cross_encoder := manifest.cross_encoder) is not None:
        try:
            raw_relevance = (directory / RELEVANCE_FILE).read_bytes()
        except OSError:
            raise ConfigError(
                _STALE, errors={"index": ["The relevance scores are missing."]}
            ) from None
        matrix: NDArray[np.float32] = np.load(io.BytesIO(raw_relevance), allow_pickle=False)
        if sha256(raw_relevance) != cross_encoder.relevance_sha256 or matrix.shape != (
            len(entries),
            len(manifest.recipe_ids),
        ):
            raise ConfigError(
                _STALE, errors={"index": ["The relevance scores do not match the manifest."]}
            )
        relevance = {query.text: matrix[row] for row, query in enumerate(entries)}
    return RecipeIndex(manifest=manifest, vectors=vectors, queries=queries, relevance=relevance)


def _npy_bytes(vectors: NDArray[np.float32]) -> bytes:
    buffer = io.BytesIO()
    np.save(buffer, vectors.astype(np.float32), allow_pickle=False)
    return buffer.getvalue()


def main(argv: Sequence[str] | None = None) -> int:  # pragma: no cover - downloads the model
    """Build and write the index from the normalized recipes."""
    from nutricart.adapters.embeddings.fastembed import create, create_cross_encoder
    from nutricart.config import load_settings
    from nutricart.recipes.library import LIBRARY_INDEX, LIBRARY_RECIPES, load_recipes

    parser = argparse.ArgumentParser(
        prog="python -m nutricart.retrieval.index", description=__doc__
    )
    parser.add_argument("--library", choices=sorted(LIBRARY_RECIPES), default="project")
    args = parser.parse_args(argv)
    settings = load_settings(mode="offline")
    recipes_path = settings.resolve(settings.paths.data_dir) / LIBRARY_RECIPES[args.library]
    recipes = load_recipes(recipes_path)
    vectors, queries, manifest, relevance = build_index(
        recipes,
        recipes_path.read_bytes(),
        create(settings),
        settings.embeddings,
        scorer=create_cross_encoder(settings),
        rerank=settings.rerank,
    )
    directory = settings.resolve(settings.paths.index_dir) / LIBRARY_INDEX[args.library]
    write_index(directory, vectors, queries, manifest, relevance)
    sys.stdout.write(
        f"indexed {len(recipes)} recipes and {len(queries)} queries "
        f"({manifest.dimension} dimensions) into {directory}\n"
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
