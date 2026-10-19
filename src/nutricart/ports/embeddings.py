# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Sentence embeddings, used to build the committed recipe index."""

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
