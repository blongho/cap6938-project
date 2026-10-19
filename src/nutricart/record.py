# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Records the live responses that offline mode replays.

Run it through nox, which selects cached mode, points writes at the committed fixtures and
paces calls for the providers' free plans::

    uv run nox -s record -- --split dev     # model replies for the benchmark notes
    uv run nox -s record -- nutrients       # FoodData Central foods for the nutrient table

Each note's outcome is printed by note id only. The fixtures it writes contain responses,
never keys: credentials travel in request headers, which are not recorded. After recording
nutrients, run ``uv run nox -s codegen`` to rebuild the nutrient table from the fixtures.
"""

import argparse
import sys
from collections.abc import Sequence
from typing import get_args

from nutricart.benchmark import load_notes
from nutricart.config import IntakeSettings, LlmSettings, NutritionSettings, Settings, load_settings
from nutricart.domain.errors import ConfigError, ExternalServiceError, NutriCartError
from nutricart.domain.models import Split
from nutricart.kg.loader import load_knowledge_graph
from nutricart.middleware.nutrients import ManagedNutrients
from nutricart.middleware.stack import build_cache_store, build_invoker
from nutricart.nutrition.table import OVERRIDES_FILE, build_nutrition_table, load_overrides
from nutricart.observability.logging import configure_logging
from nutricart.observability.redaction import Redactor
from nutricart.recipes.library import RECIPES_FILE, load_recipes
from nutricart.registry import create_nutrient_source
from nutricart.service import NutriCartService
from nutricart.yamlio import read_mapping

_UNREADABLE = "config/base.yaml could not be read."


def main(argv: Sequence[str] | None = None) -> int:
    """Record live responses: model replies for benchmark notes, or nutrient-table foods.

    Returns:
        0 when everything was recorded, 1 when a provider call failed or the nutrient table
        has gaps, 2 when the process was not started for recording.
    """
    parser = argparse.ArgumentParser(prog="nutricart.record", description=__doc__)
    parser.add_argument("target", nargs="?", choices=("intake", "nutrients"), default="intake")
    parser.add_argument("--split", choices=[*get_args(Split), "all"], default="dev")
    args = parser.parse_args(argv)

    settings = load_settings()
    if not settings.cache.record_fixtures:
        sys.stderr.write("Start the recorder with `uv run nox -s record`.\n")
        return 2
    base = read_mapping(
        settings.root / "config" / "base.yaml", shown="config/base.yaml", message=_UNREADABLE
    )
    configure_logging(
        settings.logging.level,
        redactor=Redactor(settings.secret_values()),
        static_fields={"service": "nutricart-record", "mode": settings.mode},
    )
    if args.target == "nutrients":
        if settings.nutrition != NutritionSettings.model_validate(base["nutrition"]):
            sys.stderr.write(
                "Warning: the nutrition settings differ from config/base.yaml. Codegen "
                "rebuilds the table with the committed defaults.\n"
            )
        return _record_nutrients(settings)
    defaults = (
        LlmSettings.model_validate(base["llm"]),
        IntakeSettings.model_validate(base["intake"]),
    )
    if (settings.llm, settings.intake) != defaults:
        sys.stderr.write(
            "Warning: the LLM or intake settings differ from config/base.yaml. Offline mode "
            "only replays replies recorded with the committed defaults.\n"
        )
    split = None if args.split == "all" else args.split
    service = NutriCartService(settings)
    failures = 0
    try:
        for note in load_notes(settings.resolve(settings.paths.data_dir), split):
            try:
                profile = service.parse_intake(note.note)
            except ExternalServiceError as exc:
                failures += 1
                outcome = f"failed ({exc.code})"
            except NutriCartError as exc:
                outcome = f"recorded, parse refused ({exc.code})"
            else:
                questions = len(profile.ambiguities)
                outcome = f"recorded, {questions} question(s)" if questions else "recorded"
            sys.stdout.write(f"{note.id}: {outcome}\n")
            sys.stdout.flush()
    finally:
        service.close()
    return 1 if failures else 0


def _record_nutrients(settings: Settings) -> int:
    """Link every library ingredient live, recording each search and food it fetches."""
    data_dir = settings.resolve(settings.paths.data_dir)
    kg = load_knowledge_graph(settings.resolve(settings.paths.kg_dir))
    recipes = load_recipes(data_dir / RECIPES_FILE)
    invoker = build_invoker(
        settings, "nutrients", tracer=None, cache_store=build_cache_store(settings)
    )
    source = ManagedNutrients(create_nutrient_source(settings), invoker)

    def report(kg_id: str, outcome: str) -> None:
        sys.stdout.write(f"{kg_id}: {outcome}\n")
        sys.stdout.flush()

    try:
        rows = build_nutrition_table(
            kg,
            recipes,
            source,
            settings.nutrition,
            load_overrides(data_dir / OVERRIDES_FILE),
            progress=report,
        )
    except ExternalServiceError as exc:
        sys.stdout.write(f"stopped: {exc.code}\n")
        return 1
    except ConfigError as exc:
        for kg_id, messages in exc.errors.items():
            for message in messages:
                sys.stdout.write(f"gap {kg_id}: {message}\n")
        return 1
    overridden = sum(row.linked_by == "override" for row in rows)
    sys.stdout.write(f"recorded {len(rows)} ingredients, {overridden} by override\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
