# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Records the live responses that offline mode replays.

Run it through nox, which selects cached mode, points writes at the committed fixtures and
paces calls for the providers' free plans::

    uv run nox -s record -- --split dev     # model replies for the dev notes and demo notes
    uv run nox -s record -- conversations   # the agent's replies for the dev conversations
    uv run nox -s record -- conversations --only cv-001
    uv run nox -s record -- explanations    # first-plan explanations: scenarios, dev notes
    uv run nox -s record -- baseline --split dev   # the A0 baseline's week for each note
    uv run nox -s record -- --split test --attempts 5   # replies for attempts 2 to 5 too
    uv run nox -s record -- --split dev --config config/ablations/A5.yaml   # an ablation's
    uv run nox -s record -- nutrients       # FoodData Central foods for the nutrient table
    uv run nox -s record -- links           # the searches for every gold link's ingredient

``--attempts`` records the intake and baseline replies of every evaluation attempt up to that
number, for pass^k; each attempt after the first has its own key. Each note's outcome is
printed by note id only. The fixtures it writes contain responses,
never keys: credentials travel in request headers, which are not recorded. After recording
nutrients, run ``uv run nox -s codegen`` to rebuild the nutrient table from the fixtures.
"""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import get_args

from nutricart.benchmark import load_conversations, load_gold_links, load_notes
from nutricart.config import IntakeSettings, LlmSettings, NutritionSettings, Settings, load_settings
from nutricart.domain.errors import ConfigError, ExternalServiceError, NutriCartError
from nutricart.domain.models import Split
from nutricart.evaluation.linking import names as link_names
from nutricart.kg.loader import load_knowledge_graph
from nutricart.middleware.nutrients import ManagedNutrients
from nutricart.middleware.stack import build_cache_store, build_invoker
from nutricart.nutrition.hybrid import SIMILARITY_FILE, load_similarity
from nutricart.nutrition.table import (
    OVERRIDES_FILE,
    build_nutrition_table,
    load_needs,
    load_overrides,
)
from nutricart.observability.context import attempt_scope
from nutricart.observability.logging import configure_logging
from nutricart.observability.redaction import Redactor
from nutricart.recipes.archive import NEEDS_FILE
from nutricart.recipes.library import RECIPES_FILE, load_recipes
from nutricart.registry import create_nutrient_source
from nutricart.scenarios import load_scenarios
from nutricart.service import NutriCartService
from nutricart.yamlio import read_mapping

_UNREADABLE = "config/base.yaml could not be read."
# The bound EvalSettings.attempts validates.
_MAX_ATTEMPTS = 20


def main(argv: Sequence[str] | None = None) -> int:
    """Record live responses: model replies for benchmark notes, or nutrient-table foods.

    Returns:
        0 when everything was recorded, 1 when a provider call failed or the nutrient table
        has gaps, 2 when the process was not started for recording.
    """
    parser = argparse.ArgumentParser(prog="nutricart.record", description=__doc__)
    parser.add_argument(
        "target",
        nargs="?",
        choices=("intake", "conversations", "explanations", "baseline", "nutrients", "links"),
        default="intake",
    )
    parser.add_argument("--split", choices=[*get_args(Split), "all"], default="dev")
    parser.add_argument("--only", action="append", default=[], help="a conversation id")
    parser.add_argument(
        "--attempts", type=int, choices=range(1, _MAX_ATTEMPTS + 1), default=1, metavar="K"
    )
    parser.add_argument("--config", type=Path, help="an ablation file, as eval runs it")
    args = parser.parse_args(argv)

    settings = load_settings(forced=(args.config,) if args.config else ())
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
    if args.target == "links":
        return _record_links(settings)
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
    if (settings.llm, settings.intake) != defaults and args.config is None:
        sys.stderr.write(
            "Warning: the LLM or intake settings differ from config/base.yaml. Offline mode "
            "only replays replies recorded with the committed defaults.\n"
        )
    split = None if args.split == "all" else args.split
    if args.target == "conversations":
        return _record_conversations(settings, split, frozenset(args.only))
    if args.target == "explanations":
        return _record_explanations(settings, split)
    if args.target == "baseline":
        return _record_baseline(settings, split, args.attempts)
    data_dir = settings.resolve(settings.paths.data_dir)
    notes = [(note.id, note.note) for note in load_notes(data_dir, split)]
    if split != "test":
        # The demo's own notes are planned offline like the dev notes, so they are recorded
        # with them; scenarios that name a benchmark note are already in the list.
        notes += [
            (f"scenario {scenario.id}", scenario.note or "")
            for scenario in load_scenarios(data_dir)
            if scenario.note_id is None
        ]
    service = NutriCartService(settings)
    failures = 0
    try:
        for attempt, (name, text) in _attempts(notes, args.attempts):
            try:
                with attempt_scope(attempt):
                    profile = service.parse_intake(text)
            except ExternalServiceError as exc:
                failures += 1
                outcome = f"failed ({exc.code})"
            except NutriCartError as exc:
                outcome = f"recorded, parse refused ({exc.code})"
            else:
                questions = len(profile.ambiguities)
                outcome = f"recorded, {questions} question(s)" if questions else "recorded"
            sys.stdout.write(f"{name}{_numbered(attempt)}: {outcome}\n")
            sys.stdout.flush()
    finally:
        service.close()
    return 1 if failures else 0


def _attempts[ItemT](items: Sequence[ItemT], attempts: int) -> list[tuple[int, ItemT]]:
    """Every item for attempt 1, then again for each later attempt."""
    return [(attempt, item) for attempt in range(1, attempts + 1) for item in items]


def _numbered(attempt: int) -> str:
    return f" attempt {attempt}" if attempt > 1 else ""


def _record_conversations(settings: Settings, split: Split | None, only: frozenset[str]) -> int:
    """Replay each scripted conversation against the live agent, recording every reply.

    A conversation stops at the first turn whose model call failed: a turn answered only in
    part would change every later request, and offline replay could never match them. Run
    the command again to resume; recorded replies are reused.
    """
    data_dir = settings.resolve(settings.paths.data_dir)
    notes = {note.id: note.note for note in load_notes(data_dir)}
    service = NutriCartService(settings)
    failures = 0
    try:
        for conversation in load_conversations(data_dir):
            if (split and conversation.split != split) or (only and conversation.id not in only):
                continue
            result, view = service.start_session(notes[conversation.note_id])
            if view is None:
                sys.stdout.write(f"{conversation.id}: no session ({result.status})\n")
                failures += 1
                continue
            for number, turn in enumerate(conversation.turns, start=1):
                if turn.say is not None:
                    reply = service.revise(view.id, turn.say)
                    if reply.error_code is not None:
                        sys.stdout.write(
                            f"{conversation.id}: turn {number} failed ({reply.error_code})\n"
                        )
                        failures += 1
                        break
                    view = reply.session
                    kinds = ", ".join(outcome.action.kind for outcome in reply.outcomes)
                    sys.stdout.write(f"{conversation.id}: turn {number} recorded ({kinds})\n")
                elif view.pending:
                    confirm = turn.event == "confirm"
                    view = service.resolve(view.id, view.pending[-1].id, confirm=confirm).session
                    done = "confirmed" if confirm else "declined"
                    sys.stdout.write(f"{conversation.id}: turn {number} {done}\n")
                else:
                    sys.stdout.write(f"{conversation.id}: turn {number} had nothing to confirm\n")
                sys.stdout.flush()
    finally:
        service.close()
    return 1 if failures else 0


def _record_baseline(settings: Settings, split: Split | None, attempts: int) -> int:
    """Ask the A0 baseline for each note's week, recording the model's reply.

    A reply that does not validate is recorded too: it is the baseline's answer, and the
    evaluation scores it as an error.
    """
    data_dir = settings.resolve(settings.paths.data_dir)
    service = NutriCartService(settings)
    failures = 0
    try:
        for attempt, note in _attempts(load_notes(data_dir, split), attempts):
            with attempt_scope(attempt):
                outcome = service.baseline(note.note)
            if outcome.error_code is not None and outcome.error_code.value.startswith("EXTERNAL"):
                failures += 1
                result = f"failed ({outcome.error_code.value})"
            elif outcome.error_code is not None:
                result = f"recorded, reply invalid ({outcome.error_code.value})"
            else:
                result = "recorded"
            sys.stdout.write(f"{note.id}{_numbered(attempt)}: {result}\n")
            sys.stdout.flush()
    finally:
        service.close()
    return 1 if failures else 0


def _record_explanations(settings: Settings, split: Split | None) -> int:
    """Explain the first plan of each demo scenario and each note, recording the model's reply.

    The notes' explanations are the ones whose sentences are labelled for groundedness
    (``nox -s eval -- groundedness``). A note that does not plan ``ok`` has nothing to explain.
    """
    data_dir = settings.resolve(settings.paths.data_dir)
    notes = [
        (f"scenario {scenario.id}", scenario.note or "") for scenario in load_scenarios(data_dir)
    ]
    notes += [(note.id, note.note) for note in load_notes(data_dir, split)]
    service = NutriCartService(settings)
    failures = 0
    try:
        for name, text in notes:
            result, view = service.start_session(text)
            if view is None or result.status != "ok":
                sys.stdout.write(f"{name}: no plan to explain ({result.status})\n")
                continue
            try:
                explanation = service.explain(view.id)
            except ExternalServiceError as exc:
                failures += 1
                sys.stdout.write(f"{name}: failed ({exc.code})\n")
                continue
            sys.stdout.write(
                f"{name}: recorded, {len(explanation.sentences)} sentence(s) "
                f"kept, {len(explanation.dropped)} dropped\n"
            )
            sys.stdout.flush()
    finally:
        service.close()
    return 1 if failures else 0


def _record_links(settings: Settings) -> int:
    """Record the searches for every gold link's ingredient, so linkers can be scored offline.

    Every name the table build could search is recorded, label and aliases, on both splits:
    a search is input, not a label, so recording the test split's searches reveals nothing.
    """
    data_dir = settings.resolve(settings.paths.data_dir)
    kg = load_knowledge_graph(settings.resolve(settings.paths.kg_dir))
    invoker = build_invoker(
        settings, "nutrients", tracer=None, cache_store=build_cache_store(settings)
    )
    source = ManagedNutrients(create_nutrient_source(settings), invoker)
    failures = 0
    for kg_id in sorted(load_gold_links(data_dir)):
        try:
            for name in link_names(kg, kg_id):
                source.search(
                    name,
                    limit=settings.nutrition.search_limit,
                    data_types=settings.nutrition.data_types,
                )
        except ExternalServiceError as exc:
            failures += 1
            sys.stdout.write(f"{kg_id}: failed ({exc.code})\n")
            continue
        sys.stdout.write(f"{kg_id}: recorded\n")
        sys.stdout.flush()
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
        built = build_nutrition_table(
            kg,
            recipes,
            source,
            settings.nutrition,
            load_overrides(data_dir / OVERRIDES_FILE),
            optional=load_needs(data_dir / NEEDS_FILE),
            similarity=load_similarity(data_dir / SIMILARITY_FILE),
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
    overridden = sum(row.linked_by == "override" for row in built.rows)
    sys.stdout.write(
        f"recorded {len(built.rows)} ingredients, {overridden} by override; "
        f"{len(built.gaps)} archive ingredient(s) with gaps\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
