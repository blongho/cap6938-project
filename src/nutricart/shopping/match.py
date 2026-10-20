# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Choosing a store product for each shopping-list item, the same way for every store.

A product is a candidate when its description, without the brand, names the item well
enough: the FoodData Central linker's word score must reach a configured minimum. A product
that lacks a word of the name is never a candidate, and neither is one in a form the name
does not ask for, such as garlic powder for garlic. Store descriptions name the food last
and add describing words ("Organic Long Grain White Rice"), so the score ignores where the
name stands and tolerates more extra words than it does for FoodData Central.

Among candidates, the confidence blends the name score with the **size fit**: the share of
the bought packages the week actually uses, so a 16 oz bag fits 12 oz better than a 5 lb
sack.

A package's size is compared with the item in the same kind of measure: weight with weight,
volume with volume, a count with a count. A weighed package also compares with any item
through the item's weight from the nutrient table. A can on the list is one can per package.
When no comparison is possible the size fit is a configured neutral value and one package
is bought. An item without a candidate stays on the list unmatched, so the dietitian still
has every item.

Searches run in parallel, up to ``max_concurrent_searches`` at once and never more than the
store's rate per second, which the middleware's rate limit still enforces. Given the
previous version's result, an item identical in name, amount, unit and section keeps its
match without a search, so a revision searches only for what it changed. Those matches are
the session's own, never a cache.

When the store prices its products, the match carries one package's price, and the result
totals packages times price: once for the items to buy, once for the pantry staples. The
totals are estimates from today's prices and count every package bought, although a jar of
cumin lasts many weeks.
"""

import contextvars
import hashlib
import re
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal
from typing import Final, Literal

from nutricart.config import CommerceSettings
from nutricart.domain.models import (
    CommerceResult,
    ProductMatch,
    ProductOption,
    ShoppingItem,
    ShoppingList,
    StoreProduct,
)
from nutricart.nutrition.linker import score
from nutricart.nutrition.units import MILLILITRES
from nutricart.ports.commerce import CommercePort
from nutricart.shopping.units import COUNT_UNITS, GRAMS_PER_OUNCE, OUNCES_PER_POUND

Measure = Literal["weight", "volume", "count"]

# A package size as stores write it: "16 oz", "1/2 gal", "32 fl. oz", "12 ct".
_SIZE: Final = re.compile(
    r"(\d+(?:\.\d+)?)(?:\s*/\s*(\d+))?\s*"
    r"(fl\.?\s*oz|oz|lbs?|kg|g|ml|l|gal|qt|pt|ct|count|each|pk|pack)\b",
    re.IGNORECASE,
)
_PER_UNIT: Final[dict[str, tuple[Measure, Decimal]]] = {
    "oz": ("weight", GRAMS_PER_OUNCE),
    "lb": ("weight", GRAMS_PER_OUNCE * OUNCES_PER_POUND),
    "g": ("weight", Decimal(1)),
    "kg": ("weight", Decimal(1000)),
    "fl oz": ("volume", MILLILITRES["fl oz"]),
    "tsp": ("volume", MILLILITRES["tsp"]),
    "tbsp": ("volume", MILLILITRES["tbsp"]),
    "ml": ("volume", Decimal(1)),
    "l": ("volume", Decimal(1000)),
    "gal": ("volume", Decimal("3785.41")),
    "qt": ("volume", Decimal("946.353")),
    "pt": ("volume", Decimal("473.176")),
    "ct": ("count", Decimal(1)),
}
_SYNONYMS: Final = {"lbs": "lb", "count": "ct", "each": "ct", "pk": "ct", "pack": "ct"}
_CAN: Final = "can"
_PIECE: Final = "piece"
# Store descriptions name the food anywhere and carry more describing words than FoodData
# Central's, so where the name stands is ignored and six extra words halve specificity.
_HEAD_WEIGHT: Final = 0.0
_EXTRA_WORDS_HALVING: Final = 6.0


@dataclass(frozen=True, slots=True)
class Amount:
    """A quantity in a base unit: grams, millilitres or items."""

    measure: Measure
    value: Decimal


def parse_size(size: str | None) -> Amount | None:
    """The first amount a package size states, or ``None`` when it states none."""
    if not size or (match := _SIZE.search(size)) is None:
        return None
    numerator, denominator, word = match.groups()
    word = " ".join(word.lower().replace(".", " ").split())
    unit = "fl oz" if word.startswith("fl") else _SYNONYMS.get(word, word)
    measure, factor = _PER_UNIT[unit]
    value = Decimal(numerator) / Decimal(denominator or 1) * factor
    return Amount(measure, value) if value > 0 else None


def item_amount(item: ShoppingItem) -> Amount | None:
    """The item's quantity in a base unit, or ``None`` for a unit with no fixed size.

    Only whole pieces count against a package's count: a clove or a slice is part of what a
    store sells, so those compare by weight instead.
    """
    if item.unit == _PIECE:
        return Amount("count", item.quantity)
    if item.unit in COUNT_UNITS:
        return None
    if item.unit in _PER_UNIT:
        measure, factor = _PER_UNIT[item.unit]
        return Amount(measure, item.quantity * factor)
    return None


def packages_for(item: ShoppingItem, size: str | None) -> tuple[int, float] | None:
    """How many packages cover the item and the share of them it uses, or ``None``."""
    package = parse_size(size)
    if package is None:
        return None
    if item.unit == _CAN and package.measure != "count":
        return int(item.quantity.to_integral_value(rounding=ROUND_CEILING)), 1.0
    need = item_amount(item)
    if need is None or need.measure != package.measure:
        if package.measure != "weight" or item.grams is None or item.grams <= 0:
            return None
        need = Amount("weight", item.grams)
    count = int((need.value / package.value).to_integral_value(rounding=ROUND_CEILING))
    count = max(count, 1)
    return count, float(need.value / (package.value * count))


class ProductMatcher:
    """Matches a shopping list against one store's search."""

    def __init__(
        self, store: CommercePort, settings: CommerceSettings, *, rate_per_s: float | None = None
    ) -> None:
        """Create the matcher.

        Args:
            store: The store's search, usually wrapped in the middleware chain.
            settings: Location, search size, concurrency and scoring weights.
            rate_per_s: The store's rate limit. Searches in flight are capped at it, because
                more would only queue in the limiter until it refuses one.
        """
        self._store = store
        self._settings = settings
        cap = settings.max_concurrent_searches
        self._workers = cap if rate_per_s is None else max(1, min(cap, int(rate_per_s)))

    def match(
        self, shopping_list: ShoppingList, *, reuse: CommerceResult | None = None
    ) -> CommerceResult:
        """Return one match per item, in list order.

        Args:
            shopping_list: The list to match.
            reuse: The previous version's result; unchanged items keep their matches.

        Raises:
            ExternalServiceError: The store's search failed after retries, or, offline, a
                search has no fixture. The caller decides how to degrade.
        """
        return with_totals(
            CommerceResult(
                provider=self._store.name,
                matches=self._matches(shopping_list.items, reuse),
                idempotency_key=idempotency_key(shopping_list),
            )
        )

    def _matches(
        self, items: Sequence[ShoppingItem], reuse: CommerceResult | None
    ) -> tuple[ProductMatch, ...]:
        kept: dict[tuple[str, Decimal, str, bool], ProductMatch] = {}
        if reuse is not None and reuse.provider == self._store.name:
            kept = {_same(match.item): match for match in reuse.matches}
        found = {
            index: kept[_same(item)].model_copy(update={"item": item})
            for index, item in enumerate(items)
            if _same(item) in kept
        }
        missing = [(index, item) for index, item in enumerate(items) if index not in found]
        if missing:
            workers = min(self._workers, len(missing))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                # Each search runs in a copy of this context, so its spans join the run's trace.
                futures = {
                    index: pool.submit(contextvars.copy_context().run, self._match_item, item)
                    for index, item in missing
                }
                found |= {index: future.result() for index, future in futures.items()}
        return tuple(found[index] for index in range(len(items)))

    def _match_item(self, item: ShoppingItem) -> ProductMatch:
        settings = self._settings
        result = self._store.search(
            item.name, location_id=settings.location_id or None, limit=settings.search_limit
        )
        options: list[ProductOption] = []
        for product in result.products:
            name_score = name_match(item, product)
            if name_score is None or name_score < settings.min_name_score:
                continue
            sized = packages_for(item, product.size)
            packages, fit = sized if sized is not None else (1, settings.unknown_size_fit)
            weight = settings.size_fit_weight
            options.append(
                ProductOption(
                    product_id=product.product_id,
                    description=product.description,
                    size=product.size,
                    packages=packages,
                    price=product.price,
                    confidence=round((1 - weight) * name_score + weight * fit, 6),
                )
            )
        if not options:
            return ProductMatch(item=item, matched=False)
        # Best first; a tie keeps the store's relevance order.
        options.sort(key=lambda option: -option.confidence)
        best, *rest = options
        return _matched(item, best, tuple(rest[: settings.alternatives]))


def choose(commerce: CommerceResult, item_name: str, product_id: str) -> CommerceResult | None:
    """The result with one item's alternative chosen instead, or ``None`` when it has none.

    The product chosen before becomes the first alternative, so the choice can be undone, and
    the totals are recomputed.
    """
    matches = list(commerce.matches)
    for index, match in enumerate(matches):
        if match.item.name != item_name or match.product_id is None or match.packages is None:
            continue
        picked = next((o for o in match.alternatives if o.product_id == product_id), None)
        if picked is None:
            return None
        before = ProductOption(
            product_id=match.product_id,
            description=match.description or match.product_id,
            size=match.size,
            packages=match.packages,
            price=match.price,
            confidence=match.confidence,
        )
        others = tuple(o for o in match.alternatives if o.product_id != product_id)
        matches[index] = _matched(match.item, picked, (before, *others))
        return with_totals(commerce.model_copy(update={"matches": tuple(matches)}))
    return None


def with_totals(commerce: CommerceResult) -> CommerceResult:
    """The result with its cost totals computed from its matches."""
    to_buy = [match for match in commerce.matches if not match.item.pantry]
    pantry = [match for match in commerce.matches if match.item.pantry]
    return commerce.model_copy(
        update={
            "estimated_cost": cost(to_buy),
            "pantry_cost": cost(pantry),
            "unpriced": sum(match.price is None for match in to_buy),
        }
    )


def _matched(
    item: ShoppingItem, option: ProductOption, alternatives: tuple[ProductOption, ...]
) -> ProductMatch:
    return ProductMatch(
        item=item,
        matched=True,
        product_id=option.product_id,
        description=option.description,
        size=option.size,
        packages=option.packages,
        confidence=option.confidence,
        price=option.price,
        alternatives=alternatives,
    )


def _same(item: ShoppingItem) -> tuple[str, Decimal, str, bool]:
    """What decides an item's match: the same name, amount, unit and section match alike."""
    return item.name, item.quantity, item.unit, item.pantry


def cost(matches: Sequence[ProductMatch]) -> Decimal | None:
    """Packages times price over the priced matches, or ``None`` when none has a price."""
    totals = [
        match.price * match.packages
        for match in matches
        if match.price is not None and match.packages is not None
    ]
    return sum(totals, Decimal(0)) if totals else None


def name_match(item: ShoppingItem, product: StoreProduct) -> float | None:
    """How well the product's description, without its brand, names the item."""
    description = product.description
    if product.brand:
        description = re.sub(re.escape(product.brand), " ", description, flags=re.IGNORECASE)
    return score(
        item.name,
        description,
        canned=item.unit == _CAN,
        head_weight=_HEAD_WEIGHT,
        extra_words_halving=_EXTRA_WORDS_HALVING,
    )


def idempotency_key(shopping_list: ShoppingList) -> str:
    """A digest of the list, so a retried cart call for the same list adds nothing twice."""
    return hashlib.sha256(shopping_list.model_dump_json().encode("utf-8")).hexdigest()
