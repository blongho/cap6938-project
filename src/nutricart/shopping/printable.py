# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Escaped, printable handoffs without redistributing store descriptions or prices."""

import csv
import io
from collections.abc import Mapping
from html import escape

from nutricart.agent.session import meal_name
from nutricart.domain.models import Recipe, SessionView
from nutricart.shopping.review import purchases, summarize_purchases
from nutricart.shopping.units import format_quantity


def purchase_csv(view: SessionView) -> str:
    """Export stable version identity, purchase quantities and human verification state."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(
        (
            "item",
            "needed",
            "owned",
            "remaining",
            "unit",
            "packages",
            "product_id",
            "label_review",
            "version",
        )
    )
    for row in purchases(view):
        values = (
            row.item.name,
            str(row.item.quantity),
            str(row.owned),
            str(row.remaining),
            row.item.unit,
            str(row.packages) if row.packages is not None else "Unknown",
            row.product_id or "No match",
            "Reviewed by dietitian" if row.label_verified else "Not verified",
            str(view.current.number),
        )
        writer.writerow(
            tuple(
                "'" + value if value.startswith(("=", "+", "-", "@", "\t", "\r")) else value
                for value in values
            )
        )
    return buffer.getvalue()


def printable_plan(view: SessionView, recipes: Mapping[str, Recipe]) -> str:
    """Create a self-contained document for browser printing, with no original intake note."""
    result = view.current.result
    profile, plan = result.profile, result.plan
    title = f"NutriCart · approved version {view.current.number}"
    parts = [
        f"<!doctype html><html lang='en'><meta charset='utf-8'><title>{escape(title)}</title>",
        "<style>body{font:16px/1.5 system-ui,sans-serif;color:#172b27;background:white;"
        "max-width:1100px;margin:2rem auto;padding:1rem}"
        "table{border-collapse:collapse;width:100%;margin:1rem 0}"
        "th,td{padding:.5rem;border:1px solid #a9b7b1;text-align:left;overflow-wrap:anywhere}"
        "thead{display:table-header-group}tr{break-inside:avoid}h2{break-after:avoid}"
        "@media print{body{margin:0;font-size:10pt}@page{margin:15mm}}</style>",
        f"<body><h1>{escape(title)}</h1><p>Research prototype "
        f"· synthetic data only. Drafted for professional "
        f"review; not a medical device.</p>",
        "<p>Recipe checks do not verify store product labels. "
        "Product names and prices remain in the app. Print "
        "this page using your browser's Print command.</p>",
    ]
    if profile and plan:
        parts.append(
            f"<p>Household: {profile.servings} people. Portions "
            f"below are per person. Store: {escape(view.store_id or 'Configured store')}.</p>"
        )
        parts.append(
            "<h2>Meal plan</h2><table><thead><tr><th>Meal</th><th>Recipe</th><th>Servings "
            "per person</th></tr></thead><tbody>"
        )
        for meal in sorted(
            plan.slots,
            key=lambda m: (m.day, ("breakfast", "lunch", "dinner", "snack").index(m.slot)),
        ):
            parts.append(
                f"<tr><td>{escape(meal_name(meal.day, meal.slot))}</td>"
                f"<td>{escape(recipes[meal.recipe_id].title)}</td>"
                f"<td>{format_quantity(meal.scale)}</td></tr>"
            )
        parts.append("</tbody></table>")
        parts.append(
            f"<p>Average planned day per person: {plan.totals.kcal} "
            f"kcal; protein {plan.totals.protein_g} g; fat {plan.totals.fat_g} "
            f"g; carbohydrate {plan.totals.carb_g} g.</p>"
        )
    summary = summarize_purchases(view)
    rows, unpriced = summary.lines, summary.unpriced
    parts.append(
        f"<h2>Shopping checklist</h2><p>{unpriced} purchase "
        f"item(s) have no price. Prices are estimates shown "
        f"in the app; verify them at the store.</p>"
    )
    parts.append(
        "<table><thead><tr><th>Done</th><th>Item</th><th>Need "
        "/ owned / remaining</th><th>Packages</th><th>Product "
        "ID</th><th>Label review</th></tr></thead><tbody>"
    )
    for row in rows:
        label = "Reviewed by dietitian" if row.label_verified else "Not verified — check label"
        quantity = f"{row.item.quantity} / {row.owned} / {row.remaining} {row.item.unit}"
        parts.append(
            f"<tr><td>☐</td><td>{escape(row.item.name)}</td><td>{escape(quantity)}</td>"
            f"<td>{row.packages if row.packages is not None else 'Unknown'}</td>"
            f"<td>{escape(row.product_id or 'No match')}</td><td>{label}</td></tr>"
        )
    return "".join([*parts, "</tbody></table></body></html>"])
