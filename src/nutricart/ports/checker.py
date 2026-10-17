# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The symbolic safety gate. It, not the LLM, decides what is safe (ADR-001, ADR-003)."""

from typing import Protocol

from nutricart.domain.models import ClientProfile, ForbiddenSet, Recipe, Violation


class Checker(Protocol):
    """Compiles a profile into forbidden KG nodes and checks recipes against them."""

    def compile_constraints(self, profile: ClientProfile) -> ForbiddenSet:
        """Close the profile's allergens, diet and exclusions over the knowledge graph."""
        ...

    def check(self, recipe: Recipe, forbidden: ForbiddenSet) -> tuple[Violation, ...]:
        """Return every violation in ``recipe``.

        An ingredient the KG cannot resolve is itself a violation, so the check fails closed.
        """
        ...
