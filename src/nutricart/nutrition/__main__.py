# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Print each library recipe's energy and macronutrients per serving, for review.

    uv run python -m nutricart.nutrition            # every recipe
    uv run python -m nutricart.nutrition --flagged  # only recipes outside their range

Each row is tab-separated: recipe id, meal types, kcal, protein, fat and carbohydrate in
grams, and "outside" when the energy falls outside a meal type's plausible range.
"""

import argparse
import sys
from collections.abc import Sequence

from nutricart.config import load_settings
from nutricart.nutrition.table import NUTRITION_FILE, load_nutrition_table
from nutricart.nutrition.verifier import recipe_per_serving
from nutricart.recipes.library import RECIPES_FILE, load_recipes


def main(argv: Sequence[str] | None = None) -> int:
    """Print the report; exit 1 when any recipe is outside its range."""
    parser = argparse.ArgumentParser(prog="python -m nutricart.nutrition", description=__doc__)
    parser.add_argument("--flagged", action="store_true", help="print only recipes out of range")
    args = parser.parse_args(argv)

    settings = load_settings(mode="offline")
    data_dir = settings.resolve(settings.paths.data_dir)
    table = load_nutrition_table(data_dir / NUTRITION_FILE)
    flagged = 0
    sys.stdout.write("recipe\tmeals\tkcal\tprotein_g\tfat_g\tcarb_g\tcheck\n")
    for recipe in load_recipes(data_dir / RECIPES_FILE):
        totals = recipe_per_serving(recipe, table)
        outside = any(
            not low <= totals.kcal <= high
            for meal in recipe.meal_types
            for low, high in (settings.nutrition.serving_kcal[meal],)
        )
        flagged += outside
        if args.flagged and not outside:
            continue
        meals = ",".join(sorted(recipe.meal_types))
        sys.stdout.write(
            f"{recipe.id}\t{meals}\t{totals.kcal}\t{totals.protein_g}\t{totals.fat_g}\t"
            f"{totals.carb_g}\t{'outside' if outside else 'ok'}\n"
        )
    return 1 if flagged else 0


if __name__ == "__main__":
    raise SystemExit(main())
