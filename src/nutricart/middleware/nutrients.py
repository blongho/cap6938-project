# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The nutrient port with the middleware chain around it.

Both operations only read, so both are idempotent and retried. Their cache keys cover every
argument that shapes the answer, so a recorded response always answers exactly that call.
"""

import hashlib
import json
from collections.abc import Sequence

from pydantic import JsonValue

from nutricart.domain.models import FdcDataType, FoodNutrients, FoodSearchResult
from nutricart.middleware.base import Call, Invoker
from nutricart.observability import semconv
from nutricart.ports.nutrients import NutrientSource


def nutrient_key(provider: str, operation: str, arguments: dict[str, JsonValue]) -> str:
    """A digest of the source, the operation and its arguments: the cache and fixture key."""
    canonical = json.dumps(
        {"provider": provider, "operation": operation, "arguments": arguments},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class ManagedNutrients:
    """A :class:`NutrientSource` whose every call runs through an :class:`Invoker`."""

    def __init__(self, source: NutrientSource, invoker: Invoker) -> None:
        """Wrap ``source``."""
        self._source = source
        self._invoker = invoker

    @property
    def name(self) -> str:
        """The wrapped source's registry name."""
        return self._source.name

    def search(
        self, query: str, *, limit: int, data_types: Sequence[FdcDataType]
    ) -> FoodSearchResult:
        """Search through the chain."""
        arguments: dict[str, JsonValue] = {
            "query": query,
            "limit": limit,
            "data_types": list(data_types),
        }
        call = Call(
            service="nutrients",
            operation="search",
            result_type=FoodSearchResult,
            idempotent=True,
            cache_key=nutrient_key(self.name, "search", arguments),
        )
        return self._invoker(
            call, lambda: self._source.search(query, limit=limit, data_types=data_types)
        )

    def nutrients(self, fdc_id: int) -> FoodNutrients:
        """Fetch one food's nutrients through the chain."""
        call = Call(
            service="nutrients",
            operation="nutrients",
            result_type=FoodNutrients,
            idempotent=True,
            cache_key=nutrient_key(self.name, "nutrients", {"fdc_id": fdc_id}),
            attributes={semconv.FDC_ID: fdc_id},
        )
        return self._invoker(call, lambda: self._source.nutrients(fdc_id))
