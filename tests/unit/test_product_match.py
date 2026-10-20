# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Matching: the right food in a sensible package, or no match, never a wrong product."""

from collections.abc import Mapping, Sequence
from decimal import Decimal

import pytest

from nutricart.config import Settings
from nutricart.domain.errors import ExternalUnavailable
from nutricart.domain.models import (
    CommerceResult,
    ProductMatch,
    ProductOption,
    ProductSearchResult,
    ShoppingItem,
    ShoppingList,
    StoreLocationId,
    StoreProduct,
)
from nutricart.shopping.match import (
    Amount,
    ProductMatcher,
    choose,
    idempotency_key,
    name_match,
    packages_for,
    parse_size,
    with_totals,
)


class Shelf:
    """A store whose search returns fixed products per term, recording each search."""

    def __init__(self, products: Mapping[str, Sequence[tuple[str, str]]]) -> None:
        self._products = products
        self.searches: list[tuple[str, StoreLocationId | None, int]] = []

    @property
    def name(self) -> str:
        return "shelf"

    def search(
        self, term: str, *, location_id: StoreLocationId | None, limit: int
    ) -> ProductSearchResult:
        self.searches.append((term, location_id, limit))
        return ProductSearchResult(
            term=term,
            products=tuple(
                StoreProduct(
                    product_id=f"p{index}", description=f"Acme {name}", brand="Acme", size=size
                )
                for index, (name, size) in enumerate(self._products.get(term, ()))
            ),
        )


def item(name: str, quantity: str, unit: str, grams: str | None = None) -> ShoppingItem:
    return ShoppingItem(
        name=name,
        quantity=Decimal(quantity),
        unit=unit,
        grams=Decimal(grams) if grams is not None else None,
    )


@pytest.mark.parametrize(
    ("size", "measure", "value"),
    [
        ("16 oz", "weight", Decimal("453.592")),
        ("1 lb", "weight", Decimal("453.592")),
        ("1/2 gal", "volume", Decimal("1892.705")),
        ("32 fl. oz", "volume", Decimal("946.352")),
        ("12 ct", "count", Decimal(12)),
        ("1 each", "count", Decimal(1)),
        ("6 ct / 5.3 oz", "count", Decimal(6)),
    ],
)
def test_package_sizes_are_read_as_stores_write_them(
    size: str, measure: str, value: Decimal
) -> None:
    amount = parse_size(size)
    assert amount is not None
    assert amount.measure == measure
    assert abs(amount.value - value) < Decimal("0.01")


@pytest.mark.parametrize("size", [None, "", "family size", "0 oz"])
def test_a_size_without_an_amount_is_unknown(size: str | None) -> None:
    assert parse_size(size) is None


def test_packages_cover_the_quantity_in_the_same_measure() -> None:
    eggs = packages_for(item("eggs", "40", "piece"), "12 ct")
    assert eggs is not None
    assert eggs[0] == 4
    assert eggs[1] == pytest.approx(40 / 48)
    rice = packages_for(item("rice", "14", "oz"), "2 lb")
    assert rice is not None
    assert rice[0] == 1


def test_a_can_is_one_can_whatever_it_weighs() -> None:
    assert packages_for(item("black beans", "3", "can"), "15 oz") == (3, 1.0)


def test_other_units_compare_through_the_items_weight() -> None:
    garlic = packages_for(item("garlic", "25", "clove", grams="75"), "8 oz")
    assert garlic is not None
    assert garlic[0] == 1
    assert packages_for(item("cumin", "2", "tbsp"), "1.5 oz") is None
    assert packages_for(item("lemon", "8", "piece"), "family size") is None


def test_the_brand_does_not_count_against_the_name() -> None:
    almonds = StoreProduct(product_id="a", description="Acme Whole Almonds", brand="Acme")
    branded = StoreProduct(product_id="b", description="Acme Whole Almonds")
    with_brand = name_match(item("almond", "1", "oz"), almonds)
    without = name_match(item("almond", "1", "oz"), branded)
    assert with_brand is not None
    assert without is not None
    assert with_brand > without


def test_the_matcher_prefers_the_food_over_another_form(settings: Settings) -> None:
    shelf = Shelf({"garlic": [("Garlic Powder", "3 oz"), ("Fresh Garlic Bulbs", "8 oz")]})
    garlic = item("garlic", "25", "clove", grams="75")
    result = ProductMatcher(shelf, settings.commerce).match(ShoppingList(items=(garlic,)))
    [match] = result.matches
    assert match.matched
    assert match.description == "Acme Fresh Garlic Bulbs"
    assert match.packages == 1
    assert 0 < match.confidence <= 1
    commerce = settings.commerce
    assert shelf.searches == [("garlic", commerce.location_id or None, commerce.search_limit)]


def test_a_buy_as_name_passes_over_a_smaller_package_in_another_form(
    settings: Settings,
) -> None:
    # Sticks fit a teaspoon better by size, but the list asks for ground cinnamon.
    products = [("Ground Cinnamon", "2.37 oz"), ("Cinnamon Sticks", "0.75 oz")]
    shelf = Shelf({"ground cinnamon": products, "cinnamon": products})
    plain = item("cinnamon", "1", "tsp", grams="2.6")
    ground = item("ground cinnamon", "1", "tsp", grams="2.6")
    matcher = ProductMatcher(shelf, settings.commerce)
    assert matcher.match(ShoppingList(items=(plain,))).matches[0].size == "0.75 oz"
    [match] = matcher.match(ShoppingList(items=(ground,))).matches
    assert match.description == "Acme Ground Cinnamon"
    assert match.packages == 1


def test_an_item_with_only_wrong_products_stays_unmatched(settings: Settings) -> None:
    shelf = Shelf({"garlic": [("Garlic Powder", "3 oz")], "milk": [("Oat Drink", "64 fl oz")]})
    items = (item("garlic", "3", "clove"), item("milk", "20", "fl oz"))
    result = ProductMatcher(shelf, settings.commerce).match(ShoppingList(items=items))
    assert [match.matched for match in result.matches] == [False, False]
    assert [match.item for match in result.matches] == list(items)
    assert result.provider == "shelf"


def test_the_size_breaks_a_tie_between_equally_named_products(settings: Settings) -> None:
    shelf = Shelf({"rice": [("Rice", "10 lb"), ("Rice", "1 lb")]})
    result = ProductMatcher(shelf, settings.commerce).match(
        ShoppingList(items=(item("rice", "14", "oz"),))
    )
    assert result.matches[0].size == "1 lb"


def test_the_idempotency_key_is_the_lists_digest() -> None:
    first = ShoppingList(items=(item("rice", "14", "oz"),))
    assert idempotency_key(first) == idempotency_key(first.model_copy())
    assert idempotency_key(first) != idempotency_key(
        ShoppingList(items=(item("rice", "15", "oz"),))
    )
    assert len(idempotency_key(first)) == 64


def test_amounts_are_plain_values() -> None:
    assert Amount("weight", Decimal(1)) == Amount("weight", Decimal(1))


def test_the_cost_totals_packages_times_price_apart_for_the_pantry(settings: Settings) -> None:
    class PricedShelf(Shelf):
        def search(
            self, term: str, *, location_id: StoreLocationId | None, limit: int
        ) -> ProductSearchResult:
            result = super().search(term, location_id=location_id, limit=limit)
            prices = {"rice": Decimal("2.50"), "salt": Decimal("1.00")}
            return result.model_copy(
                update={
                    "products": tuple(
                        p.model_copy(update={"price": prices.get(term)}) for p in result.products
                    )
                }
            )

    shelf = PricedShelf(
        {"rice": [("Rice", "1 lb")], "salt": [("Salt", "26 oz")], "kale": [("Kale", "8 oz")]}
    )
    rice = item("rice", "28", "oz")
    salt = ShoppingItem(name="salt", quantity=Decimal(1), unit="tsp", pantry=True)
    kale = item("kale", "4", "oz")
    result = ProductMatcher(shelf, settings.commerce).match(ShoppingList(items=(rice, kale, salt)))
    assert result.matches[0].packages == 2
    assert result.estimated_cost == Decimal("5.00")
    assert result.pantry_cost == Decimal("1.00")
    assert result.unpriced == 1
    assert result.currency == "USD"


def test_without_any_price_there_is_no_cost(settings: Settings) -> None:
    shelf = Shelf({"rice": [("Rice", "1 lb")]})
    result = ProductMatcher(shelf, settings.commerce).match(
        ShoppingList(items=(item("rice", "8", "oz"),))
    )
    assert result.estimated_cost is None
    assert result.pantry_cost is None
    assert result.unpriced == 1


def test_unchanged_items_keep_their_match_without_a_search(settings: Settings) -> None:
    shelf = Shelf({"rice": [("Rice", "1 lb")], "kale": [("Kale", "8 oz")]})
    matcher = ProductMatcher(shelf, settings.commerce)
    rice, kale = item("rice", "8", "oz"), item("kale", "4", "oz")
    first = matcher.match(ShoppingList(items=(rice,)))
    shelf.searches.clear()
    second = matcher.match(ShoppingList(items=(rice, kale)), reuse=first)
    assert [term for term, *_ in shelf.searches] == ["kale"]
    assert second.matches[0] == first.matches[0]
    # A changed amount is searched again, since its packages may differ.
    shelf.searches.clear()
    matcher.match(ShoppingList(items=(item("rice", "40", "oz"),)), reuse=first)
    assert [term for term, *_ in shelf.searches] == ["rice"]


def test_parallel_searches_keep_list_order_and_raise_the_stores_error(
    settings: Settings,
) -> None:
    names = [
        "apple",
        "banana",
        "carrot",
        "daikon",
        "eggplant",
        "fennel",
        "grape",
        "kale",
        "leek",
        "mango",
        "okra",
        "pear",
        "quince",
        "radish",
        "squash",
        "tomato",
        "yam",
        "zucchini",
    ]
    shelf = Shelf({name: [(name.title(), "1 lb")] for name in names})
    items = tuple(item(name, "8", "oz") for name in names)
    result = ProductMatcher(shelf, settings.commerce).match(ShoppingList(items=items))
    assert [match.item.name for match in result.matches] == names
    assert all(match.matched for match in result.matches)

    class Down(Shelf):
        def search(
            self, term: str, *, location_id: StoreLocationId | None, limit: int
        ) -> ProductSearchResult:
            raise ExternalUnavailable("kroger")

    with pytest.raises(ExternalUnavailable):
        ProductMatcher(Down({}), settings.commerce).match(ShoppingList(items=items))


def test_searches_in_flight_never_exceed_the_rate_per_second(settings: Settings) -> None:
    shelf = Shelf({})
    slow = ProductMatcher(shelf, settings.commerce, rate_per_s=1.0)
    fast = ProductMatcher(shelf, settings.commerce, rate_per_s=100.0)
    assert slow._workers == 1
    assert fast._workers == settings.commerce.max_concurrent_searches


def test_runner_up_products_are_kept_best_first(settings: Settings) -> None:
    shelf = Shelf(
        {
            "rice": [
                ("Rice", "10 lb"),
                ("Rice", "1 lb"),
                ("Long Grain Rice", "2 lb"),
                ("Rice", "5 lb"),
            ]
        }
    )
    [match] = (
        ProductMatcher(shelf, settings.commerce)
        .match(ShoppingList(items=(item("rice", "14", "oz"),)))
        .matches
    )
    assert match.size == "1 lb"
    confidences = [match.confidence, *(o.confidence for o in match.alternatives)]
    assert confidences == sorted(confidences, reverse=True)
    assert len(match.alternatives) == settings.commerce.alternatives


def test_choosing_an_alternative_swaps_it_in_and_recomputes_the_cost(
    settings: Settings,
) -> None:
    rice = item("rice", "14", "oz")
    match = ProductMatch(
        item=rice,
        matched=True,
        product_id="small",
        description="Rice",
        size="1 lb",
        packages=1,
        price=Decimal("2.00"),
        confidence=0.9,
        alternatives=(
            ProductOption(
                product_id="big",
                description="Rice",
                size="5 lb",
                packages=1,
                price=Decimal("6.50"),
                confidence=0.7,
            ),
        ),
    )
    commerce = with_totals(
        CommerceResult(provider="shelf", matches=(match,), idempotency_key="a" * 32)
    )
    assert commerce.estimated_cost == Decimal("2.00")
    chosen = choose(commerce, "rice", "big")
    assert chosen is not None
    [after] = chosen.matches
    assert (after.product_id, after.price) == ("big", Decimal("6.50"))
    assert [o.product_id for o in after.alternatives] == ["small"]
    assert chosen.estimated_cost == Decimal("6.50")
    assert choose(commerce, "rice", "nowhere") is None
    assert choose(commerce, "kale", "big") is None
