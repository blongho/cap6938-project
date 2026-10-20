# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Sentence embeddings and cross-encoder scores, used to build the committed recipe index."""

from collections.abc import Sequence
from typing import Protocol

import numpy as np
from numpy.typing import NDArray


class Embedder(Protocol):
    """Turns texts into unit-length vectors, one row per text."""

    @property
    def name(self) -> str:
        """The model's name, recorded in the index manifest."""
        ...

    def embed(self, texts: Sequence[str]) -> NDArray[np.float32]:
        """Return a ``(len(texts), dimension)`` matrix of L2-normalized vectors."""
        ...


class PairScorer(Protocol):
    """Scores how relevant each document is to one query, reading both together."""

    @property
    def name(self) -> str:
        """The model's name, recorded in the index manifest."""
        ...

    def score(self, query: str, documents: Sequence[str]) -> NDArray[np.float32]:
        """Return one relevance logit per document, in document order."""
        ...
