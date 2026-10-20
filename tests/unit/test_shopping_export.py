# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The CSV carries NutriCart's own list plus product ids, and never runs as a formula."""

import csv
import io
from decimal import Decimal

from nutricart.domain.models import (
    CommerceResult,
    IngredientLine,
    ProductMatch,
    Recipe,
    ShoppingItem,
    ShoppingList,
)
from nutricart.shopping.export import COLUMNS, shopping_csv

RECIPE = Recipe(
    id="lentil-soup",
    title="=HYPERLINK(evil) lentil soup",
    meal_types=frozenset({"lunch"}),
    servings=2,
    ingredients=(IngredientLine(raw="x", name="lentils", quantity=Decimal(1), unit="g"),),
    source="Test",
    license="CC-BY-4.0",
)
LENTILS = ShoppingItem(
    name="lentils", quantity=Decimal("1.50"), unit="lb", recipe_ids=("lentil-soup",)
)
ONION = ShoppingItem(name="onion", quantity=Decimal(3), unit="piece")


def rows(text: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(text)))


def test_the_list_without_a_store() -> None:
    text = shopping_csv(
        ShoppingList(items=(LENTILS, ONION)), recipes={RECIPE.id: RECIPE}, commerce=None
    )
    assert text.splitlines()[0] == ",".join(COLUMNS)
    first, second = rows(text)
    assert (first["item"], first["quantity"], first["unit"]) == ("lentils", "1.5", "lb")
    assert first["recipes"] == "'=HYPERLINK(evil) lentil soup"
    assert (second["store_product_id"], second["packages"]) == ("", "")
    assert first["section"] == "to buy"


def test_pantry_staples_are_marked_in_the_section_column() -> None:
    salt = ShoppingItem(name="salt", quantity=Decimal("0.25"), unit="tsp", pantry=True)
    text = shopping_csv(ShoppingList(items=(ONION, salt)), recipes={}, commerce=None)
    assert [row["section"] for row in rows(text)] == ["to buy", "pantry"]


def test_matches_add_only_the_product_id_and_packages() -> None:
    commerce = CommerceResult(
        provider="kroger",
        matches=(
            ProductMatch(
                item=LENTILS,
                matched=True,
                product_id="0001111041700",
                description="Store lentils",
                size="16 oz",
                packages=2,
                confidence=0.8,
                price=Decimal("1.89"),
            ),
            ProductMatch(item=ONION, matched=False),
        ),
        idempotency_key="a" * 32,
    )
    text = shopping_csv(
        ShoppingList(items=(LENTILS, ONION)), recipes={RECIPE.id: RECIPE}, commerce=commerce
    )
    first, second = rows(text)
    assert (first["store_product_id"], first["packages"]) == ("0001111041700", "2")
    assert "Store lentils" not in text
    assert "1.89" not in text
    assert second["store_product_id"] == ""
