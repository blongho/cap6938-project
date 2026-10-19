# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""A grocery store's product search. Never purchases anything.

The port is store-neutral and small: a store only searches its products. Choosing the product
for each shopping-list item is NutriCart's own logic (:mod:`nutricart.shopping.match`), so
every store is matched by the same scoring and a new store needs only a search adapter.
Offline runs replay hand-written fixtures through the cache middleware, so no separate mock
adapter exists.
"""

from typing import Protocol

from nutricart.domain.models import ProductSearchResult, StoreLocationId


class CommercePort(Protocol):
    """A grocery store integration."""

    @property
    def name(self) -> str:
        """Registry name, recorded in fixture keys and traces."""
        ...

    def search(
        self, term: str, *, location_id: StoreLocationId | None, limit: int
    ) -> ProductSearchResult:
        """Return up to ``limit`` products for a term, near ``location_id`` when given."""
        ...
