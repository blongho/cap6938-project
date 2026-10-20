# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Invented store products that offline mode replays instead of a real store's.

A store's terms may forbid keeping its responses, as Kroger's do, so offline product search
cannot replay recorded replies. Instead ``data/commerce/products.yaml`` lists invented
products per search term, and codegen renders them into fixtures in exactly the format the
cache middleware replays, keyed as the managed store's search would key them. Offline runs
therefore go through the same adapter-facing code as live ones.
"""

import datetime
import hashlib
from collections.abc import Mapping
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Final

from pydantic import Field, StringConstraints, ValidationError

from nutricart.domain.errors import ConfigError, validation_messages
from nutricart.domain.models import (
    FrozenModel,
    IngredientName,
    Label,
    Price,
    ProductSearchResult,
    StoreProduct,
)
from nutricart.middleware.cache import fixture_entry
from nutricart.middleware.commerce import search_key
from nutricart.yamlio import read_mapping

CATALOGUE_FILE: Final = Path("commerce/products.yaml")
NAMESPACE: Final = "commerce.search"
_INVALID: Final = "The offline product catalogue is invalid. Each entry in errors names a field."
_ID_PREFIX: Final = "demo-"
_ID_HEX: Final = 12

Size = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]


class Catalogue(FrozenModel):
    """The authored catalogue: a brand, and products as (name, size, price) per search term.

    Prices are invented like the products, in dollars per package.
    """

    written: datetime.date
    brand: Label
    products: dict[IngredientName, tuple[tuple[Label, Size, Price], ...]] = Field(min_length=1)


def load_catalogue(path: Path) -> Catalogue:
    """Read and validate the catalogue.

    Raises:
        ConfigError: The file is missing or does not match the schema.
    """
    raw = read_mapping(path, shown=path.name, message=_INVALID)
    try:
        return Catalogue.model_validate(raw)
    except ValidationError as exc:
        raise ConfigError(_INVALID, errors=validation_messages(exc)) from None


def search_results(catalogue: Catalogue) -> dict[str, ProductSearchResult]:
    """Each term's search result, products in the order written."""
    return {
        term: ProductSearchResult(
            term=term,
            products=tuple(
                _product(f"{catalogue.brand} {name}", catalogue.brand, size, price)
                for name, size, price in products
            ),
        )
        for term, products in catalogue.products.items()
    }


def render_fixtures(
    catalogue: Catalogue, *, provider: str, location_id: str | None, limit: int
) -> Mapping[str, str]:
    """Fixture file name to file text, for every term, as the managed search keys them."""
    recorded_at = datetime.datetime.combine(catalogue.written, datetime.time(), datetime.UTC)
    files: dict[str, str] = {}
    for term, result in search_results(catalogue).items():
        key = search_key(provider, term, location_id=location_id, limit=limit)
        shown = result.model_copy(update={"products": result.products[:limit]})
        files[f"{key}.json"] = fixture_entry(
            NAMESPACE, key, shown.model_dump_json(), recorded_at=recorded_at
        )
    return files


def _product(description: str, brand: str, size: str, price: Decimal) -> StoreProduct:
    digest = hashlib.sha256(description.encode("utf-8")).hexdigest()[:_ID_HEX]
    return StoreProduct(
        product_id=f"{_ID_PREFIX}{digest}",
        description=description,
        brand=brand,
        size=size,
        price=price,
    )
