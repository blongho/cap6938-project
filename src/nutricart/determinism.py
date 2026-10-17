# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The one place seeds are derived (implementation plan §13.1).

Each consumer gets its own stream derived from the configured seed and a purpose string,
so adding a random draw in one component never shifts the draws of another and runs stay
reproducible.
"""

import hashlib
import random


def derive_seed(seed: int, purpose: str) -> int:
    """Derive a stable 64-bit seed for one purpose from the run seed."""
    digest = hashlib.sha256(f"{seed}:{purpose}".encode()).digest()
    return int.from_bytes(digest[:8], "big")


def derive_rng(seed: int, purpose: str) -> random.Random:
    """Return a private random generator for one purpose."""
    return random.Random(derive_seed(seed, purpose))  # noqa: S311 - simulation, not security
