# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The fastembed adapter batches texts and returns unit-length float32 rows."""

from collections.abc import Iterable

import numpy as np
from numpy.typing import NDArray

from nutricart.adapters.embeddings.fastembed import FastEmbedder


class FakeModel:
    def __init__(self) -> None:
        self.calls: list[tuple[list[str], int]] = []

    def embed(self, documents: list[str], batch_size: int) -> Iterable[NDArray[np.float64]]:
        self.calls.append((documents, batch_size))
        return (np.asarray([len(text), 0.0, 3.0]) if text else np.zeros(3) for text in documents)


def test_rows_are_normalized_float32_and_zero_rows_stay_zero() -> None:
    model = FakeModel()
    embedder = FastEmbedder(model, name="fake", batch_size=8)
    rows = embedder.embed(["abcd", ""])
    assert embedder.name == "fake"
    assert rows.dtype == np.float32
    np.testing.assert_allclose(rows[0], [0.8, 0.0, 0.6], rtol=1e-6)
    np.testing.assert_array_equal(rows[1], [0, 0, 0])
    assert model.calls == [(["abcd", ""], 8)]
