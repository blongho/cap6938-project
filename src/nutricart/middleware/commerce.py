# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The commerce port with the middleware chain around it.

Product search only reads, so it is idempotent and retried. Its cache key covers every
argument that shapes the answer. Whether a reply is ever stored is the chain's decision, not
this wrapper's: the service gives commerce a cache only in offline mode, where it replays
hand-written fixtures, because the store's terms forbid keeping its responses.
"""

from pydantic import JsonValue

from nutricart.domain.models import ProductSearchResult, StoreLocationId
from nutricart.middleware.base import Call, Invoker, request_key
from nutricart.ports.commerce import CommercePort


class ManagedCommerce:
    """A :class:`CommercePort` whose every call runs through an :class:`Invoker`."""

    def __init__(self, store: CommercePort, invoker: Invoker) -> None:
        """Wrap ``store``."""
        self._store = store
        self._invoker = invoker

    @property
    def name(self) -> str:
        """The wrapped store's registry name."""
        return self._store.name

    def search(
        self, term: str, *, location_id: StoreLocationId | None, limit: int
    ) -> ProductSearchResult:
        """Search through the chain."""
        call = Call(
            service="commerce",
            operation="search",
            result_type=ProductSearchResult,
            idempotent=True,
            cache_key=search_key(self.name, term, location_id=location_id, limit=limit),
        )
        return self._invoker(
            call, lambda: self._store.search(term, location_id=location_id, limit=limit)
        )


def search_key(provider: str, term: str, *, location_id: str | None, limit: int) -> str:
    """The cache and fixture key of one product search."""
    arguments: dict[str, JsonValue] = {"term": term, "location_id": location_id, "limit": limit}
    return request_key(provider, "search", arguments)
