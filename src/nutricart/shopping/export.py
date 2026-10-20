# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The shopping list as CSV, produced for every ``ok`` plan and the fallback when no store answers.

The file carries NutriCart's own list and, for a matched item, only the store's product id
and the number of packages. Product descriptions stay in the app: a store's terms may forbid
passing its content on, as Kroger's do. A cell that a spreadsheet would read as a formula is
prefixed with an apostrophe, so opening the file can never run anything. Pantry staples
come last, with "pantry" in the section column.
"""

import csv
import io
from collections.abc import Mapping
from typing import Final

from nutricart.domain.models import CommerceResult, Recipe, ShoppingList
from nutricart.shopping.units import format_quantity

COLUMNS: Final = (
    "item",
    "quantity",
    "unit",
    "recipes",
    "store_product_id",
    "packages",
    "section",
)
_FORMULA_START: Final = ("=", "+", "-", "@", "\t", "\r")


def shopping_csv(
    shopping_list: ShoppingList,
    *,
    recipes: Mapping[str, Recipe],
    commerce: CommerceResult | None,
) -> str:
    """Render the list, one row per item in list order, with a header row."""
    matches = {match.item: match for match in commerce.matches} if commerce is not None else {}
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(COLUMNS)
    for item in shopping_list.items:
        match = matches.get(item)
        row = (
            item.name,
            format_quantity(item.quantity),
            item.unit,
            "; ".join(recipes[recipe_id].title for recipe_id in item.recipe_ids),
            match.product_id if match is not None and match.product_id else "",
            str(match.packages) if match is not None and match.packages else "",
            "pantry" if item.pantry else "to buy",
        )
        writer.writerow(tuple(_safe(cell) for cell in row))
    return buffer.getvalue()


def _safe(cell: str) -> str:
    return f"'{cell}" if cell.startswith(_FORMULA_START) else cell
