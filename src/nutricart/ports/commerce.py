# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Matches a verified shopping list to store products. Never purchases anything.

The port is store-neutral so the pipeline does not change when the store does. Kroger is the
only implementation (ADR-014). Offline runs replay hand-written fixtures in the store's
response shape through the cache middleware, so no separate mock adapter exists.
"""

from collections.abc import Sequence
from typing import Protocol

from nutricart.domain.models import CommerceResult, ProductMatch, ShoppingItem, StoreLocationId


class CommercePort(Protocol):
    """A grocery store integration."""

    def match_products(
        self, items: Sequence[ShoppingItem], *, location_id: StoreLocationId | None
    ) -> tuple[ProductMatch, ...]:
        """Return one match per item, in the same order, near ``location_id`` when given.

        An item without a suitable product comes back with ``matched=False``; it is never
        dropped, so the list the dietitian receives stays complete.
        """
        ...

    def checkout(self, matches: Sequence[ProductMatch], *, idempotency_key: str) -> CommerceResult:
        """Package the matches and, when the cart step is enabled, add them to a cart.

        ``idempotency_key`` is derived from the plan, so a retried call can never add the
        same items twice. No order is ever placed.
        """
        ...
