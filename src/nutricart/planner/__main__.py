# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Propose a week for a benchmark note or a note given on the command line, and print it.

    uv run python -m nutricart.planner --note-id dev-001
    uv run python -m nutricart.planner --note "Vegan, 2,000 kcal, dinners only, no soy."

Without live keys the note is parsed from the committed replies, which cover the benchmark
notes; any other note needs the live model.
"""

import argparse
import sys
from collections.abc import Sequence

from nutricart.benchmark import load_notes
from nutricart.config import load_settings
from nutricart.domain.errors import NutriCartError
from nutricart.recipes.library import RECIPES_FILE, load_recipes
from nutricart.service import NutriCartService


def main(argv: Sequence[str] | None = None) -> int:
    """Print the proposed week; exit 1 when no plan could be made."""
    parser = argparse.ArgumentParser(prog="python -m nutricart.planner", description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--note-id", help="a benchmark note id, such as dev-001")
    source.add_argument("--note", help="the text of an intake note")
    args = parser.parse_args(argv)

    settings = load_settings()
    data_dir = settings.resolve(settings.paths.data_dir)
    note = args.note
    if args.note_id is not None:
        notes = {item.id: item.note for item in load_notes(data_dir, None)}
        if args.note_id not in notes:
            sys.stderr.write(f"No benchmark note has the id {args.note_id}.\n")
            return 2
        note = notes[args.note_id]
    titles = {recipe.id: recipe.title for recipe in load_recipes(data_dir / RECIPES_FILE)}
    service = NutriCartService(settings)
    try:
        proposal = service.propose(note)
    except NutriCartError as exc:
        sys.stdout.write(f"{exc.code}: {exc}\n")
        for field, messages in exc.errors.items():
            sys.stdout.write("".join(f"  {field}: {message}\n" for message in messages))
        return 1
    finally:
        service.close()
    profile = proposal.profile
    sys.stdout.write(
        f"{profile.diet}, {profile.kcal_per_day} kcal/day, serves {profile.servings}, "
        f"{len(proposal.rejected)} candidate violations filtered out\n"
    )
    for meal in proposal.plan.slots:
        sys.stdout.write(
            f"day {meal.day}  {meal.slot:<9}  x{meal.scale:<5}  {titles[meal.recipe_id]}\n"
        )
    totals = proposal.plan.totals
    sys.stdout.write(
        f"average planned day: {totals.kcal} kcal, protein {totals.protein_g} g, "
        f"fat {totals.fat_g} g, carbohydrate {totals.carb_g} g\n"
    )
    for deviation in proposal.plan.deviations:
        sys.stdout.write(
            f"outside tolerance: {deviation.scope} {deviation.nutrient} "
            f"{deviation.actual} (target {deviation.target})\n"
        )
    for violation in proposal.violations:
        sys.stdout.write(f"VIOLATION: {violation.recipe_id}: {violation.ingredient}\n")
    return 1 if proposal.violations else 0


if __name__ == "__main__":
    raise SystemExit(main())
