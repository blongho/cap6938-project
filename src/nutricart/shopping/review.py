# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Session purchase calculations; pantry ownership never changes recipe nutrition."""

from decimal import Decimal

from nutricart.domain.models import PurchaseLine, PurchaseSummary, SessionView
from nutricart.shopping.match import packages_for


def purchases(view: SessionView) -> tuple[PurchaseLine, ...]:
    """Subtract owned quantities before rounding the remainder to store packages."""
    result = view.current.result
    if result.shopping_list is None:
        return ()
    matches = {m.item.name: m for m in result.commerce.matches} if result.commerce else {}
    rows: list[PurchaseLine] = []
    for item in result.shopping_list.items:
        owned = min(item.quantity, view.owned.get(item.name, Decimal(0)))
        remaining = item.quantity - owned
        match = matches.get(item.name)
        count: int | None = None
        cost: Decimal | None = None
        if remaining == 0:
            count, cost = 0, Decimal(0)
        elif match and match.matched:
            reduced = item.model_copy(
                update={
                    "quantity": remaining,
                    "grams": item.grams * remaining / item.quantity if item.grams else None,
                }
            )
            sized = packages_for(reduced, match.size)
            count = sized[0] if sized else match.packages
            cost = match.price * count if match.price is not None and count is not None else None
        rows.append(
            PurchaseLine(
                item=item,
                owned=owned,
                remaining=remaining,
                packages=count,
                cost=cost,
                product_id=match.product_id if match else None,
                label_verified=bool(
                    match and match.product_id and match.product_id in view.verified_products
                ),
            )
        )
    return tuple(rows)


def summarize_purchases(view: SessionView) -> PurchaseSummary:
    """Keep subtotal and price-coverage arithmetic consistent between screen and export."""
    lines = purchases(view)
    known = [line.cost for line in lines if line.cost is not None]
    commerce = view.current.result.commerce
    return PurchaseSummary(
        lines=lines,
        currency=commerce.currency if commerce else "USD",
        subtotal=sum(known, Decimal(0)) if known else None,
        unpriced=sum(line.remaining > 0 and line.cost is None for line in lines),
    )
