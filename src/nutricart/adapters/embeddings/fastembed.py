# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""fastembed: ONNX sentence embeddings and cross-encoder scores on the CPU.

Only ``nox -s index`` uses these adapters, so fastembed lives in the ``index`` dependency
group and is imported when an adapter is created, never by planning. Each model's files are
downloaded at a pinned repository commit, so every index is built with the same weights.
"""

from collections.abc import Iterable, Sequence
from typing import Any, Protocol

import numpy as np
from numpy.typing import NDArray

from nutricart.config import Settings


class _Model(Protocol):
    def embed(self, documents: list[str], batch_size: int) -> Iterable[NDArray[Any]]: ...


class _CrossEncoder(Protocol):
    def rerank(self, query: str, documents: list[str], batch_size: int) -> Iterable[float]: ...


class FastEmbedder:
    """Embeds texts with a loaded fastembed model."""

    def __init__(self, model: _Model, *, name: str, batch_size: int) -> None:
        """Wrap a loaded model.

        Args:
            model: A ``fastembed.TextEmbedding`` or a test double with its ``embed``.
            name: The model's name, for the index manifest.
            batch_size: Texts per batch.
        """
        self._model = model
        self._name = name
        self._batch_size = batch_size

    @property
    def name(self) -> str:
        """The model's name."""
        return self._name

    def embed(self, texts: Sequence[str]) -> NDArray[np.float32]:
        """Embed and L2-normalize, so a dot product is a cosine similarity."""
        rows = np.asarray(
            list(self._model.embed(list(texts), batch_size=self._batch_size)), dtype=np.float32
        )
        norms = np.linalg.norm(rows, axis=1, keepdims=True)
        return (rows / np.where(norms == 0, 1, norms)).astype(np.float32)


class FastCrossEncoder:
    """Scores query and document pairs with a loaded fastembed cross-encoder."""

    def __init__(self, model: _CrossEncoder, *, name: str, batch_size: int) -> None:
        """Wrap a loaded model.

        Args:
            model: A ``fastembed`` ``TextCrossEncoder`` or a test double with its ``rerank``.
            name: The model's name, for the index manifest.
            batch_size: Pairs per batch.
        """
        self._model = model
        self._name = name
        self._batch_size = batch_size

    @property
    def name(self) -> str:
        """The model's name."""
        return self._name

    def score(self, query: str, documents: Sequence[str]) -> NDArray[np.float32]:
        """One relevance logit per document, in document order."""
        logits = self._model.rerank(query, list(documents), batch_size=self._batch_size)
        return np.asarray(list(logits), dtype=np.float32)


def create(settings: Settings) -> FastEmbedder:  # pragma: no cover - downloads the model
    """Download the pinned model files if needed and load them."""
    from fastembed import TextEmbedding
    from huggingface_hub import snapshot_download

    embeddings = settings.embeddings
    path = snapshot_download(
        repo_id=embeddings.repository,
        revision=embeddings.revision,
        cache_dir=settings.resolve(settings.paths.models_dir),
    )
    model = TextEmbedding(embeddings.model, specific_model_path=path)
    return FastEmbedder(model, name=embeddings.model, batch_size=embeddings.batch_size)


def create_cross_encoder(settings: Settings) -> FastCrossEncoder:  # pragma: no cover
    """Download the pinned cross-encoder's files if needed and load them."""
    from fastembed.rerank.cross_encoder import TextCrossEncoder
    from huggingface_hub import snapshot_download

    rerank = settings.rerank
    path = snapshot_download(
        repo_id=rerank.repository,
        revision=rerank.revision,
        cache_dir=settings.resolve(settings.paths.models_dir),
        # The repository holds several exports of the same weights; only one is used.
        allow_patterns=["onnx/model.onnx", "*.json", "vocab.txt"],
    )
    model = TextCrossEncoder(rerank.model, specific_model_path=path)
    return FastCrossEncoder(model, name=rerank.model, batch_size=rerank.batch_size)
