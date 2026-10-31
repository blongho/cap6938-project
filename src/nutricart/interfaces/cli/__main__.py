# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""NutriCart on the command line: plan a week from an intake note.

    nutricart plan --note-id dev-001
    nutricart plan --file note.txt --json
    echo "Vegan, 2,000 kcal, dinners only." | nutricart plan --file -
    nutricart plan --file note.txt --answer "Which allergy?=Peanut only"

The command calls the same service as the API and the demo, so it plans, checks and refuses
exactly as they do. Without live keys the note is read from the committed replies, which
cover the benchmark notes; any other note needs live mode.

Exit status: 0 a plan, 3 a question to answer first, 1 no plan (infeasible or a failed
external call), 2 a usage or configuration error.
"""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final, TextIO

from nutricart.benchmark import load_notes
from nutricart.config import load_settings
from nutricart.domain.errors import ConfigError, NutriCartError
from nutricart.domain.models import ClarifyingAnswer, PlanResult
from nutricart.service import NutriCartService

EXIT_PLANNED: Final = 0
EXIT_NO_PLAN: Final = 1
EXIT_USAGE: Final = 2
EXIT_QUESTION: Final = 3


def main(argv: Sequence[str] | None = None, *, stdin: TextIO | None = None) -> int:
    """Run one command; the exit status says how it ended (see the module docstring)."""
    parser = argparse.ArgumentParser(prog="nutricart", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    plan = commands.add_parser("plan", help="plan a week from an intake note")
    source = plan.add_mutually_exclusive_group(required=True)
    source.add_argument("--note-id", help="a benchmark note id, such as dev-001")
    source.add_argument("--note", help="the text of an intake note")
    source.add_argument("--file", type=Path, help="a UTF-8 file holding the note, or - for stdin")
    plan.add_argument(
        "--answer",
        action="append",
        default=[],
        metavar="QUESTION=ANSWER",
        help="an answer to a question NutriCart asked; repeat for several",
    )
    plan.add_argument("--json", action="store_true", help="print the whole result as JSON")
    args = parser.parse_args(argv)

    try:
        settings = load_settings()
        note = _note(args, settings.resolve(settings.paths.data_dir), stdin or sys.stdin)
        answers = [_answer(item) for item in args.answer]
    except (ConfigError, ValueError, OSError) as exc:
        _error(exc)
        return EXIT_USAGE
    service = NutriCartService(settings)
    try:
        result = service.plan(note, answers)
        titles = {recipe_id: recipe.title for recipe_id, recipe in service.recipes.items()}
    except NutriCartError as exc:
        _error(exc)
        return EXIT_USAGE
    finally:
        service.close()
    if args.json:
        sys.stdout.write(result.model_dump_json(indent=2) + "\n")
    else:
        _print(result, titles)
    if result.status == "ok":
        return EXIT_PLANNED
    return EXIT_QUESTION if result.status == "needs_clarification" else EXIT_NO_PLAN


def _note(args: argparse.Namespace, data_dir: Path, stdin: TextIO) -> str:
    if args.note is not None:
        return str(args.note)
    if args.file is not None:
        return stdin.read() if str(args.file) == "-" else args.file.read_text(encoding="utf-8")
    notes = {item.id: item.note for item in load_notes(data_dir)}
    if args.note_id not in notes:
        raise ValueError(f"No benchmark note has the id {args.note_id}.")
    return notes[args.note_id]


def _answer(text: str) -> ClarifyingAnswer:
    question, separator, answer = text.partition("=")
    if not separator:
        raise ValueError("Give each answer as QUESTION=ANSWER.")
    return ClarifyingAnswer(question=question, answer=answer)


def _error(exc: Exception) -> None:
    if isinstance(exc, NutriCartError):
        sys.stderr.write(f"{exc.code.value}: {exc.message}\n")
        for name, messages in exc.errors.items():
            sys.stderr.write(f"  {name}: {'; '.join(messages)}\n")
    else:
        sys.stderr.write(f"{exc}\n")


def _print(result: PlanResult, titles: dict[str, str]) -> None:
    """A readable summary: the status, then the question, or the week and its list."""
    out = sys.stdout
    out.write(f"{result.status} · trace {result.trace_id}\n")
    if result.clarification:
        out.write(f"Question: {result.clarification}\n")
    for detail in result.details:
        out.write(f"- {detail}\n")
    for warning in result.warnings:
        out.write(f"warning: {warning}\n")
    if result.plan is not None:
        out.write("\nThe week\n")
        for meal in result.plan.slots:
            title = titles.get(meal.recipe_id, meal.recipe_id)
            out.write(f"  day {meal.day}  {meal.slot:<9}  x{meal.scale:<5}  {title}\n")
        totals = result.plan.totals
        out.write(
            f"Average planned day: {totals.kcal} kcal, protein {totals.protein_g} g, "
            f"fat {totals.fat_g} g, carbohydrate {totals.carb_g} g\n"
        )
    if result.shopping_list is not None:
        out.write("\nShopping list\n")
        for item in result.shopping_list.items:
            pantry = "  (check the pantry)" if item.pantry else ""
            out.write(f"  {item.quantity} {item.unit}  {item.name}{pantry}\n")
    if result.rejected:
        out.write(f"\nRejected by the safety check: {len(result.rejected)} recipe lines\n")


if __name__ == "__main__":
    raise SystemExit(main())
