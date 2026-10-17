# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Turns a verified shopping list into a shoppable link. Never purchases anything."""

from collections.abc import Sequence
from typing import Protocol

from nutricart.domain.models import CommerceLink, ShoppingItem


class CommercePort(Protocol):
    """A grocery integration (mock Instacart by default, ADR-004)."""

    def create_list_link(
        self, items: Sequence[ShoppingItem], *, title: str, idempotency_key: str
    ) -> CommerceLink:
        """Create a shopping-list link.

        ``idempotency_key`` is derived from the plan, so a retried call can never create a
        second list.
        """
        ...
