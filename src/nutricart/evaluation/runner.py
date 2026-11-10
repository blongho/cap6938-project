# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Runs one configuration over one split and writes what it found, with a manifest.

A run writes to ``paths.runs_dir/<run id>/``:

* ``results.jsonl``: one scored row per note and attempt;
* ``conversations.jsonl``: one graded row per scripted conversation;
* ``metrics.json``: the run's figures;
* ``run_manifest.json``: what produced them: commit, configuration, prompts, model, split.

``report`` gathers the newest run of each configuration into ``paths.reports_dir``. The test
split may be run once per configuration (CLAUDE.md, evaluation integrity): a second test run
of the same ablation, library and model is refused while the first one's manifest exists.
"""

import csv
import hashlib
import io
import json
import platform
import subprocess
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Final, get_args

from pydantic import JsonValue

from nutricart import __version__
from nutricart.benchmark import (
    BENCHMARK_DIR,
    GOLD_LISTS_FILE,
    HIDDEN_ALLERGENS_FILE,
    RELEVANCE_FILES,
    load_conversations,
    load_gold_links,
    load_gold_lists,
    load_gold_profiles,
    load_hidden_allergens,
    load_notes,
    load_relevance,
)
from nutricart.config import Settings
from nutricart.domain.errors import CacheMiss, ConfigError, ExternalServiceError
from nutricart.domain.models import (
    AblationId,
    BenchmarkNote,
    ConversationResult,
    Expected,
    Explanation,
    FieldCounts,
    GoldProfile,
    GroundednessLabel,
    LibraryName,
    NoteResult,
    Outcome,
    PlanResult,
    Recipe,
    RunManifest,
    RunMetrics,
    Split,
)
from nutricart.evaluation.components import (
    QUANTITY_TOLERANCE,
    allergen_score,
    list_score,
    lists_summary,
)
from nutricart.evaluation.grid import (
    IndependentOracle,
    filter_agreement,
    grid_profiles,
    plan_grid,
    summarize,
)
from nutricart.evaluation.groundedness import (
    CHECK_FILE,
    PLANS,
    SHEET_FILE,
    agreement,
    by_note,
    drop_counts,
    groundedness,
    judge_files,
    read_check,
    read_labels,
    render_sheet,
)
from nutricart.evaluation.linking import link_accuracy
from nutricart.evaluation.metrics import run_metrics
from nutricart.evaluation.ranking import RankerName, RankingScore, score_ranking
from nutricart.evaluation.relevance_review import REVIEW_FILE, read_review
from nutricart.evaluation.relevance_review import render as render_review
from nutricart.evaluation.relevance_review import sample as review_sample
from nutricart.evaluation.reviewer import ConversationPlayer
from nutricart.evaluation.scoring import PlanScore, Scorer, profile_counts, supports
from nutricart.evaluation.taxonomy import CATEGORIES, Failure, failures, sample
from nutricart.evaluation.taxonomy import SHEET_FILE as TAXONOMY_SHEET
from nutricart.evaluation.taxonomy import agreement as taxonomy_agreement
from nutricart.evaluation.taxonomy import counts as taxonomy_counts
from nutricart.evaluation.taxonomy import examples as taxonomy_examples
from nutricart.evaluation.taxonomy import judge_files as taxonomy_judges
from nutricart.evaluation.taxonomy import read_labels as read_taxonomy
from nutricart.evaluation.taxonomy import render_sheet as render_taxonomy
from nutricart.kg.keyword import KeywordChecker
from nutricart.kg.loader import load_knowledge_graph, normalize_name
from nutricart.kg.reasoner import KnowledgeGraphChecker
from nutricart.middleware.nutrients import ManagedNutrients
from nutricart.middleware.stack import build_fixture_store, build_invoker
from nutricart.nutrition.hybrid import SIMILARITY_FILE, load_similarity
from nutricart.nutrition.table import NUTRITION_FILE, load_nutrition_table, units_by_ingredient
from nutricart.observability import semconv
from nutricart.observability.context import attempt_scope
from nutricart.recipes.library import LIBRARY_INDEX, LIBRARY_RECIPES, RECIPES_FILE, load_recipes
from nutricart.registry import create_nutrient_source
from nutricart.retrieval.index import VECTORS_FILE, load_index
from nutricart.service import NutriCartService, build_planner

MANIFEST: Final = "run_manifest.json"
METRICS: Final = "metrics.json"
RESULTS: Final = "results.jsonl"
CONVERSATIONS: Final = "conversations.jsonl"
SUMMARY: Final = "summary.md"
_NONE: Final = "n/a"
_OUTCOMES: Final[dict[str, Outcome]] = {
    "ok": "planned",
    "needs_clarification": "asked",
    "infeasible": "infeasible",
    "error": "error",
}


@dataclass(frozen=True, slots=True)
class RunRequest:
    """One evaluation run: which configuration, on which notes."""

    ablation: AblationId
    config_files: tuple[Path, ...]
    split: Split
    only: frozenset[str] = frozenset()
    faults: Path | None = None


def run(
    settings: Settings,
    request: RunRequest,
    *,
    service: NutriCartService | None = None,
    progress: Callable[[str], None] = lambda _: None,
) -> Path:
    """Run the configuration and write its files; returns the run's directory.

    Raises:
        ConfigError: Tracing is off, a test run repeats an earlier one, ``only`` names
            nothing in the split, ``only`` is used on the test split, or faults are on
            without a fault file named (or named without being on).
    """
    if not settings.tracing.enabled:
        raise ConfigError(
            "Evaluation reads tokens and cost from each run's trace.",
            errors={"tracing.enabled": ["Turn tracing on for evaluation runs."]},
        )
    if settings.faults.enabled != (request.faults is not None):
        raise ConfigError(
            "A fault run names its fault file, and only a fault run injects faults.",
            errors={"faults": ["Pass --faults with a file that sets faults.enabled: true."]},
        )
    if request.split == "test" and request.only:
        raise ConfigError(
            "The test split is run whole.", errors={"only": ["Use it on the dev split only."]}
        )
    data_dir = settings.resolve(settings.paths.data_dir)
    notes = [
        note
        for note in load_notes(data_dir, request.split)
        if not request.only or note.id in request.only
    ]
    conversations = [
        item
        for item in load_conversations(data_dir)
        if item.split == request.split
        and settings.eval.conversations
        and settings.eval.system == "nutricart"
        and settings.eval.library == "project"
        and (not request.only or item.id in request.only or item.note_id in request.only)
    ]
    if not notes and not conversations:
        raise ConfigError("Nothing to run.", errors={"only": ["Names no note in the split."]})
    service = service or NutriCartService(settings, evaluation=True)
    if request.split == "test":
        _refuse_repeat(settings, request)
    started = _now()
    faulted = "-faults" if request.faults else ""
    run_id = (
        f"{request.ablation}{faulted}-{request.split}-{settings.eval.library}-"
        f"{started:%Y%m%dT%H%M%SZ}"
    )
    directory = settings.resolve(settings.paths.runs_dir) / run_id
    directory.mkdir(parents=True, exist_ok=False)
    gold = load_gold_profiles(data_dir)
    kg = load_knowledge_graph(settings.resolve(settings.paths.kg_dir))
    scorer = Scorer(
        kg, load_nutrition_table(data_dir / NUTRITION_FILE), settings.nutrition, settings.shopping
    )
    checker = KnowledgeGraphChecker(kg)
    library = tuple(service.recipes.values())
    supported = {
        note.id: (profile := gold[note.id].profile) is None
        or supports(profile, library, checker, settings.eval.coverage_min)
        for note in notes
    }
    note_results: list[NoteResult] = []
    for attempt in range(1, settings.eval.attempts + 1):
        for note in notes:
            progress(f"{note.id} attempt {attempt}")
            with attempt_scope(attempt):
                scored = _score_note(service, scorer, note, gold[note.id], attempt)
            note_results.append(scored.model_copy(update={"supported": supported[note.id]}))
    player = ConversationPlayer(service, kg, max_actions=settings.eval.reviewer_max_actions)
    notes_text = {note.id: note.note for note in load_notes(data_dir)}
    conversation_results: list[ConversationResult] = []
    for conversation in conversations:
        progress(conversation.id)
        conversation_results.append(player.play(conversation, notes_text[conversation.note_id]))
    metrics = run_metrics(note_results, conversation_results, settings.eval.attempts)
    manifest = RunManifest(
        run_id=run_id,
        ablation=request.ablation,
        system=settings.eval.system,
        library=settings.eval.library,
        split=request.split,
        attempts=settings.eval.attempts,
        mode=settings.mode,
        provider=settings.llm.provider,
        model=settings.llm.model,
        seed=settings.seed,
        started_at=_iso(started),
        finished_at=_iso(_now()),
        git_commit=_git(settings, "rev-parse", "HEAD"),
        git_dirty=_dirty(settings),
        nutricart_version=__version__,
        python_version=platform.python_version(),
        config_files=_hashes(
            settings.root, (settings.root / "config" / "base.yaml", *request.config_files)
        ),
        settings_sha256=settings.fingerprint(),
        prompts=dict(service.prompt_hashes()),
        notes=tuple(note.id for note in notes),
        conversations=tuple(item.id for item in conversations),
        faults=request.faults.name if request.faults else None,
    )
    _write_jsonl(directory / RESULTS, note_results)
    _write_jsonl(directory / CONVERSATIONS, conversation_results)
    (directory / METRICS).write_text(metrics.model_dump_json(indent=2) + "\n", encoding="utf-8")
    (directory / MANIFEST).write_text(manifest.model_dump_json(indent=2) + "\n", encoding="utf-8")
    (directory / SUMMARY).write_text(summary([(manifest, metrics)]), encoding="utf-8")
    return directory


def run_taxonomy(settings: Settings, split: Split, ablation: AblationId) -> Path:
    """Sample failures from the newest runs of ``ablation`` on the split, for labelling.

    Every library's newest run without faults is pooled. Writes ``sheet.csv`` (one row per
    sampled failure, with the note, the system's reasons and the rules' category where one
    applies; ``category`` and ``comment`` empty) and ``taxonomy.json`` with the runs, the
    pool size, the seed and how many rows the rules labelled; returns the directory.

    Raises:
        ConfigError: No run of the ablation on the split was found.
    """
    chosen = sorted(
        (
            (manifest, directory)
            for manifest, _, directory in _newest(settings).values()
            if manifest.ablation == ablation and manifest.split == split and not manifest.faults
        ),
        key=lambda pair: pair[0].run_id,
    )
    if not chosen:
        raise ConfigError(
            f"No {ablation} run on the {split} split was found.",
            errors={"runs": [f"Run `eval -- run --config config/ablations/{ablation}.yaml`."]},
        )
    pool: list[Failure] = []
    for manifest, directory in chosen:
        pool += failures(
            manifest.run_id,
            _read_jsonl(directory / RESULTS, NoteResult),
            _read_jsonl(directory / CONVERSATIONS, ConversationResult),
        )
    sampled = sample(pool, settings.seed)
    started = _now()
    target = (
        settings.resolve(settings.paths.runs_dir)
        / f"taxonomy-{ablation}-{split}-{started:%Y%m%dT%H%M%SZ}"
    )
    target.mkdir(parents=True, exist_ok=False)
    texts = {note.id: note.note for note in load_notes(settings.resolve(settings.paths.data_dir))}
    sheet = render_taxonomy(sampled, texts)
    (target / TAXONOMY_SHEET).write_text(sheet, encoding="utf-8")
    payload: dict[str, JsonValue] = {
        "ablation": ablation,
        "split": split,
        "started_at": _iso(started),
        "git_commit": _git(settings, "rev-parse", "HEAD"),
        "git_dirty": _dirty(settings),
        "seed": settings.seed,
        "runs": [manifest.run_id for manifest, _ in chosen],
        "failures": len(pool),
        "sampled": len(sampled),
        "labelled_by_rules": sum(1 for row in csv.DictReader(io.StringIO(sheet)) if row["rule"]),
        "categories": list(CATEGORIES),
    }
    (target / "taxonomy.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return target


def run_taxonomy_score(settings: Settings, split: Split, ablation: AblationId) -> Path:
    """Score the judges' labels of the newest taxonomy sheet for ``ablation`` on the split.

    Each ``taxonomy_<judge>.csv`` beside the sheet must hold its rows unchanged, with a
    category on every row the rules left open (ADR-053). Writes ``taxonomy_score.json`` with
    each judge's count and first example per category, rules included, every pair's
    agreement on the judged rows, and the commit and file hashes; returns its path.

    Raises:
        ConfigError: No sheet or no judge's file exists, or a file is invalid.
    """
    runs = settings.resolve(settings.paths.runs_dir)
    sheets = sorted(runs.glob(f"taxonomy-{ablation}-{split}-*/{TAXONOMY_SHEET}"))
    if not sheets:
        raise ConfigError(
            f"No {ablation} taxonomy sheet on the {split} split was found.",
            errors={"taxonomy": [f"Run `eval -- taxonomy --split {split}` first."]},
        )
    sheet = sheets[-1]
    paths = taxonomy_judges(sheet.parent)
    if not paths:
        raise ConfigError(
            "No judge has labelled the taxonomy sheet.",
            errors={sheet.parent.name: ["Add a labelled copy as taxonomy_<judge>.csv."]},
        )
    started = _now()
    judges = {name: read_taxonomy(path, sheet) for name, path in paths.items()}
    names = list(judges)
    pairs: list[JsonValue] = []
    for index, first in enumerate(names):
        for second in names[index + 1 :]:
            found = taxonomy_agreement(judges[first], judges[second])
            pairs.append(
                {
                    "judges": [first, second],
                    "rows": found.rows,
                    "same": found.same,
                    "kappa": None if found.kappa is None else round(found.kappa, 4),
                }
            )
    directory = runs / f"taxonomy-score-{ablation}-{split}-{started:%Y%m%dT%H%M%SZ}"
    directory.mkdir(parents=True, exist_ok=False)
    payload: dict[str, JsonValue] = {
        "ablation": ablation,
        "split": split,
        "sheet": sheet.parent.name,
        "started_at": _iso(started),
        "git_commit": _git(settings, "rev-parse", "HEAD"),
        "git_dirty": _dirty(settings),
        "file_sha256": dict(_hashes(settings.root, [sheet, *paths.values()])),
        "judges": [
            {
                "judge": name,
                "rows": len(labels.categories),
                "by_rules": sum(1 for item in labels.judged if item is None),
                "by_judge": sum(1 for item in labels.judged if item is not None),
                "counts": dict(taxonomy_counts(labels)),
                "examples": dict(taxonomy_examples(labels)),
            }
            for name, labels in judges.items()
        ],
        "agreement": pairs,
    }
    path = directory / "taxonomy_score.json"
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path


def report(settings: Settings) -> Path:
    """Gather the newest run of each configuration into the report directory.

    Returns:
        The summary file written.

    Raises:
        ConfigError: No run has been written yet.
    """
    newest = _newest(settings)
    if not newest:
        raise ConfigError("No evaluation run was found.", errors={"runs": ["Run one first."]})
    reports = settings.resolve(settings.paths.reports_dir)
    for manifest, metrics, _ in newest.values():
        kept = reports / "runs" / manifest.run_id
        kept.mkdir(parents=True, exist_ok=True)
        (kept / MANIFEST).write_text(manifest.model_dump_json(indent=2) + "\n", encoding="utf-8")
        (kept / METRICS).write_text(metrics.model_dump_json(indent=2) + "\n", encoding="utf-8")
    ordered = sorted(
        ((manifest, metrics) for manifest, metrics, _ in newest.values()),
        key=lambda pair: (pair[0].split, pair[0].library, pair[0].ablation),
    )
    path = reports / SUMMARY
    path.write_text(summary(ordered), encoding="utf-8")
    return path


def run_links(settings: Settings, split: Split) -> Path:
    """Score every linker on the split's gold links, replaying recorded searches offline.

    Writes ``links.json`` with each linker's accuracy and the commit, settings digest and
    similarity file hash behind it; returns its path.

    Raises:
        ConfigError: A search is not recorded, or a hit has no precomputed similarity.
    """
    data_dir = settings.resolve(settings.paths.data_dir)
    kg = load_knowledge_graph(settings.resolve(settings.paths.kg_dir))
    gold = [link for link in load_gold_links(data_dir).values() if link.split == split]
    invoker = build_invoker(
        settings, "nutrients", tracer=None, cache_store=build_fixture_store(settings)
    )
    source = ManagedNutrients(create_nutrient_source(settings), invoker)
    similarity_path = data_dir / SIMILARITY_FILE
    similarity = load_similarity(similarity_path)
    canned = {
        kg_id: "can" in units
        for kg_id, units in units_by_ingredient(load_recipes(data_dir / RECIPES_FILE)).items()
    }
    started = _now()
    try:
        scores = [
            link_accuracy(name, gold, kg, source, settings.nutrition, similarity, canned=canned)
            for name in ("naive", "hybrid", "cascade")
        ]
    except CacheMiss:
        raise ConfigError(
            "A search for a gold link is not recorded.",
            errors={"links": ["Run `uv run nox -s record -- links` with FDC_API_KEY set."]},
        ) from None
    directory = (
        settings.resolve(settings.paths.runs_dir) / f"links-{split}-{started:%Y%m%dT%H%M%SZ}"
    )
    directory.mkdir(parents=True, exist_ok=False)
    payload: dict[str, JsonValue] = {
        "split": split,
        "started_at": _iso(started),
        "git_commit": _git(settings, "rev-parse", "HEAD"),
        "git_dirty": _dirty(settings),
        "settings_sha256": settings.fingerprint(),
        "similarity_sha256": (
            hashlib.sha256(similarity_path.read_bytes()).hexdigest()
            if similarity_path.is_file()
            else None
        ),
        "linkers": [
            {
                "linker": score.linker,
                "links": score.links,
                "accuracy_at_1": round(score.at_1, 4),
                "accuracy_at_5": round(score.at_5, 4),
                "unlinked": score.unlinked,
                "missed_at_1": list(score.missed),
            }
            for score in scores
        ],
    }
    path = directory / "links.json"
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path


def run_components(settings: Settings, split: Split) -> Path:
    """Score the safety checker and the list builder on the split's gold cases, offline.

    The hidden-allergen cases are scored with the knowledge-graph checker and with A2's
    keyword checker, so the closure's value shows at component level too. Writes
    ``components.json`` with precision, recall, item F1 and quantity accuracy, every miss,
    and the commit, settings digest and file hashes behind them; returns its path.

    Raises:
        ConfigError: A gold amount cannot be weighed with the nutrient table.
    """
    data_dir = settings.resolve(settings.paths.data_dir)
    kg = load_knowledge_graph(settings.resolve(settings.paths.kg_dir))
    table = load_nutrition_table(data_dir / NUTRITION_FILE)
    recipes = {recipe.id: recipe for recipe in load_recipes(data_dir / RECIPES_FILE)}
    cases = [case for case in load_hidden_allergens(data_dir) if case.split == split]
    weeks = [case for case in load_gold_lists(data_dir) if case.split == split]
    started = _now()
    allergens = [
        allergen_score("knowledge_graph", KnowledgeGraphChecker(kg), cases),
        allergen_score("keyword", KeywordChecker(kg), cases),
    ]
    lists = [
        list_score(
            week,
            recipes=recipes,
            table=table,
            name_of=lambda kg_id: normalize_name(kg.buy_name(kg_id)),
            settings=settings.shopping,
        )
        for week in weeks
    ]
    f1, accuracy = lists_summary(lists)
    directory = (
        settings.resolve(settings.paths.runs_dir) / f"components-{split}-{started:%Y%m%dT%H%M%SZ}"
    )
    directory.mkdir(parents=True, exist_ok=False)
    files = [
        data_dir / BENCHMARK_DIR / HIDDEN_ALLERGENS_FILE,
        data_dir / BENCHMARK_DIR / GOLD_LISTS_FILE,
        data_dir / NUTRITION_FILE,
        data_dir / RECIPES_FILE,
    ]
    payload: dict[str, JsonValue] = {
        "split": split,
        "started_at": _iso(started),
        "git_commit": _git(settings, "rev-parse", "HEAD"),
        "git_dirty": _dirty(settings),
        "settings_sha256": settings.fingerprint(),
        "file_sha256": dict(_hashes(settings.root, files)),
        "hidden_allergens": [
            {
                "checker": score.checker,
                "cases": score.cases,
                "precision": _round(score.precision),
                "recall": _round(score.recall),
                "resolved_precision": _round(score.resolved_precision),
                "unresolved": list(score.unresolved),
                "true_positives": score.true_positives,
                "false_positives": score.false_positives,
                "false_negatives": score.false_negatives,
                "missed": [list(pair) for pair in score.missed],
                "false_alarms": [list(pair) for pair in score.false_alarms],
            }
            for score in allergens
        ],
        "shopping_lists": {
            "weeks": len(lists),
            "item_f1": _round(f1),
            "quantity_accuracy": _round(accuracy),
            "quantity_tolerance": str(QUANTITY_TOLERANCE),
            "by_week": [
                {
                    "case_id": score.case_id,
                    "gold": score.gold,
                    "listed": score.listed,
                    "matched": score.matched,
                    "within_tolerance": score.within_tolerance,
                    "off": list(score.off),
                }
                for score in lists
            ],
        },
    }
    path = directory / "components.json"
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path


def run_grid(settings: Settings, *, limit: int | None = None) -> Path:
    """Plan the profile grid offline and judge it with the independent oracle.

    Every diet with every set of up to ``eval.grid_max_allergens`` allergens, at every
    ``eval.grid_energy_kcal`` target, is planned from its confirmed profile with no model call
    and no store search. Writes ``grid.json`` (headline metrics, breakdowns, commit, settings
    digest and file hashes) and ``profiles.csv`` (one row per profile); returns the JSON path.
    ``limit`` plans only the first profiles, for tests.
    """
    data_dir = settings.resolve(settings.paths.data_dir)
    kg_dir = settings.resolve(settings.paths.kg_dir)
    offline = settings.model_copy(
        update={
            "mode": "offline",
            "commerce": settings.commerce.model_copy(update={"enabled": False}),
        }
    )
    service = NutriCartService(offline)
    recipes = service.recipes
    kg = load_knowledge_graph(kg_dir)
    oracle = IndependentOracle(kg_dir, kg.resolve)
    checker = KnowledgeGraphChecker(kg)
    diets, allergens = oracle.diet_ids, oracle.allergen_ids
    profiles = grid_profiles(
        diets,
        allergens,
        settings.eval.grid_energy_kcal,
        max_allergens=settings.eval.grid_max_allergens,
        servings=settings.eval.grid_servings,
    )
    if limit is not None:
        profiles = profiles[:limit]
    started = _now()
    rows = plan_grid(
        profiles,
        service.plan_confirmed,
        recipes=recipes,
        oracle=oracle,
        coverage_min=settings.eval.coverage_min,
        tolerance_pct=Decimal(str(settings.nutrition.energy_tolerance_pct)),
    )
    combos = list(dict.fromkeys((p.diet, frozenset(p.allergens)) for p in profiles))
    agreement = filter_agreement(
        combos,
        recipes,
        oracle,
        lambda profile, recipe: bool(checker.check(recipe, checker.compile_constraints(profile))),
    )
    directory = settings.resolve(settings.paths.runs_dir) / f"grid-{started:%Y%m%dT%H%M%SZ}"
    directory.mkdir(parents=True, exist_ok=False)
    files = [kg_dir / name for name in ("ingredients.yaml", "allergens.yaml", "diets.yaml")]
    files.append(data_dir / LIBRARY_RECIPES[settings.eval.library])
    payload: dict[str, JsonValue] = {
        "kind": "profile_grid",
        "library": settings.eval.library,
        "started_at": _iso(started),
        "git_commit": _git(settings, "rev-parse", "HEAD"),
        "git_dirty": _dirty(settings),
        "settings_sha256": settings.fingerprint(),
        "file_sha256": dict(_hashes(settings.root, files)),
        "diets": list(diets),
        "allergens": list(allergens),
        "energy_kcal": list(settings.eval.grid_energy_kcal),
        "max_allergens": settings.eval.grid_max_allergens,
        "recipes": len(recipes),
        "metrics": json.loads(json.dumps(summarize(rows, agreement), default=str)),
    }
    path = directory / "grid.json"
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    with (directory / "profiles.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(
            (
                "diet",
                "allergens",
                "kcal",
                "status",
                "unsafe",
                "days",
                "days_within",
                "repeated",
                "safe_breakfast",
                "safe_lunch",
                "safe_dinner",
                "justified",
                "seconds",
            )
        )
        for row in rows:
            writer.writerow(
                (
                    row.diet,
                    "|".join(row.allergens),
                    row.kcal,
                    row.status,
                    row.unsafe,
                    row.days,
                    row.days_within,
                    row.repeated,
                    row.safe_counts["breakfast"],
                    row.safe_counts["lunch"],
                    row.safe_counts["dinner"],
                    "" if row.justified is None else row.justified,
                    round(row.seconds, 4),
                )
            )
    return path


def _round(value: float | None) -> float | None:
    return None if value is None else round(value, 4)


def run_ranking(settings: Settings, split: Split) -> Path:
    """Score the planner's ranking on each library's relevance judgments for the split.

    Each library is ranked twice from the gold profiles: in dense order (ablation A3) and
    reranked. Writes ``ranking.json`` with nDCG@10 and Recall@20, every note's scores, and
    the commit, settings digest and file hashes behind them; returns its path.
    """
    data_dir = settings.resolve(settings.paths.data_dir)
    index_dir = settings.resolve(settings.paths.index_dir)
    kg = load_knowledge_graph(settings.resolve(settings.paths.kg_dir))
    table = load_nutrition_table(data_dir / NUTRITION_FILE)
    gold = load_gold_profiles(data_dir)
    splits = {note.id: note.split for note in load_notes(data_dir)}
    profiles = {note_id: row.profile for note_id, row in gold.items() if row.profile is not None}
    started = _now()
    libraries: list[JsonValue] = []
    files: list[Path] = [data_dir / NUTRITION_FILE]
    for library in get_args(LibraryName):
        judgments = [
            row for row in load_relevance(data_dir, library) if splits[row.note_id] == split
        ]
        recipes_path = data_dir / LIBRARY_RECIPES[library]
        recipes = {recipe.id: recipe for recipe in load_recipes(recipes_path)}
        index = load_index(index_dir / LIBRARY_INDEX[library])
        scores: list[RankingScore] = []
        for ranker in get_args(RankerName):
            ranked_settings = settings.model_copy(
                update={
                    "rerank": settings.rerank.model_copy(update={"enabled": ranker == "reranked"})
                }
            )
            planner = build_planner(ranked_settings, kg, recipes, index, table)
            scores.append(score_ranking(ranker, planner, judgments, profiles))
        files.extend(
            (
                recipes_path,
                data_dir / BENCHMARK_DIR / RELEVANCE_FILES[library],
                index_dir / LIBRARY_INDEX[library] / VECTORS_FILE,
            )
        )
        libraries.append({"library": library, "rankers": [_ranking(score) for score in scores]})
    directory = (
        settings.resolve(settings.paths.runs_dir) / f"ranking-{split}-{started:%Y%m%dT%H%M%SZ}"
    )
    directory.mkdir(parents=True, exist_ok=False)
    hashes: dict[str, JsonValue] = dict(_hashes(settings.root, files))
    payload: dict[str, JsonValue] = {
        "split": split,
        "started_at": _iso(started),
        "git_commit": _git(settings, "rev-parse", "HEAD"),
        "git_dirty": _dirty(settings),
        "settings_sha256": settings.fingerprint(),
        "file_sha256": hashes,
        "libraries": libraries,
    }
    path = directory / "ranking.json"
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path


def _ranking(score: RankingScore) -> JsonValue:
    return {
        "ranker": score.ranker,
        "judged_notes": score.judged,
        "scored_notes": score.scored,
        "ndcg_at_10": _rounded(score.ndcg),
        "recall_at_20": _rounded(score.recall),
        "notes": [
            {
                "note_id": note.note_id,
                "ranked": note.ranked,
                "relevant": note.relevant,
                "ndcg_at_10": _rounded(note.ndcg),
                "recall_at_20": _rounded(note.recall),
            }
            for note in score.notes
        ],
    }


def _rounded(value: float | None) -> float | None:
    return None if value is None else round(value, 4)


def run_groundedness(settings: Settings, split: Split) -> Path:
    """Write the labelling sheet for the explanations of the split's first passing plans.

    Notes are taken in file order; each that plans ``ok`` has its first plan explained from
    the recorded reply, until :data:`PLANS` are explained. Writes ``sheet.csv`` (one row per
    kept sentence, label columns empty), ``explanations.jsonl`` and ``groundedness.json``
    with the drop counts, the model, the prompt hashes and the commit; returns the directory.

    Raises:
        ConfigError: Fewer than :data:`PLANS` passing plans have a recorded explanation.
    """
    data_dir = settings.resolve(settings.paths.data_dir)
    started = _now()
    service = NutriCartService(settings)
    explained: list[tuple[str, Explanation]] = []
    not_ok: list[JsonValue] = []
    unrecorded: list[JsonValue] = []
    try:
        for note in load_notes(data_dir, split):
            if len(explained) == PLANS:
                break
            result, view = service.start_session(note.note)
            if view is None or result.status != "ok":
                not_ok.append(note.id)
                continue
            try:
                explained.append((note.id, service.explain(view.id)))
            except ExternalServiceError:
                unrecorded.append(note.id)
        prompts = dict(service.prompt_hashes())
    finally:
        service.close()
    if len(explained) < PLANS:
        raise ConfigError(
            f"Only {len(explained)} passing plans could be explained; {PLANS} are needed.",
            errors={
                "explanations": [
                    f"{len(unrecorded)} have no recorded explanation. Run `uv run nox -s "
                    f"record -- explanations --split {split}` with the live keys."
                ]
            },
        )
    directory = (
        settings.resolve(settings.paths.runs_dir) / f"groundedness-{split}-{started:%Y%m%dT%H%M%SZ}"
    )
    directory.mkdir(parents=True, exist_ok=False)
    (directory / "sheet.csv").write_text(render_sheet(explained), encoding="utf-8")
    (directory / "explanations.jsonl").write_text(
        "".join(
            json.dumps({"note_id": note_id, "explanation": item.model_dump(mode="json")}) + "\n"
            for note_id, item in explained
        ),
        encoding="utf-8",
    )
    prompt_hashes: dict[str, JsonValue] = dict(prompts)
    payload: dict[str, JsonValue] = {
        "split": split,
        "started_at": _iso(started),
        "git_commit": _git(settings, "rev-parse", "HEAD"),
        "git_dirty": _dirty(settings),
        "settings_sha256": settings.fingerprint(),
        "mode": settings.mode,
        "provider": settings.llm.provider,
        "model": settings.llm.model,
        "prompts": prompt_hashes,
        "notes": [note_id for note_id, _ in explained],
        "notes_not_ok": not_ok,
        "notes_unrecorded": unrecorded,
        "sentences_kept": sum(len(item.sentences) for _, item in explained),
        "sentences_dropped": dict(drop_counts(item for _, item in explained)),
    }
    (directory / "groundedness.json").write_text(
        json.dumps(payload, indent=2) + "\n", encoding="utf-8"
    )
    return directory


def run_groundedness_score(settings: Settings) -> Path:
    """Score each judge's labels of the groundedness sheet, and how the judges agree.

    Each ``groundedness_<judge>.csv`` beside the sheet must hold the sheet's rows unchanged
    with every row labelled (ADR-050). Writes ``groundedness_score.json`` with each judge's
    claim-level groundedness, overall and per note, every pair's agreement and Cohen's kappa,
    the author's check when ``groundedness_check.csv`` exists, and the commit and file hashes
    behind them; returns its path.

    Raises:
        ConfigError: No judge's file exists, or a file is invalid or differs from the sheet.
    """
    benchmark = settings.resolve(settings.paths.data_dir) / BENCHMARK_DIR
    sheet = benchmark / SHEET_FILE
    paths = judge_files(benchmark)
    if not paths:
        raise ConfigError(
            "No judge has labelled the groundedness sheet.",
            errors={
                SHEET_FILE: [f"Add a labelled copy as {BENCHMARK_DIR}/groundedness_<judge>.csv."]
            },
        )
    started = _now()
    judges = {name: read_labels(path, sheet) for name, path in paths.items()}
    check_path = benchmark / CHECK_FILE
    check = read_check(check_path, judges) if check_path.is_file() else None
    names = list(judges)
    pairs: list[JsonValue] = []
    for index, first in enumerate(names):
        for second in names[index + 1 :]:
            found = agreement(judges[first], judges[second])
            pairs.append(
                {
                    "judges": [first, second],
                    "sentences": found.sentences,
                    "same_verdict": found.same_verdict,
                    "same_unsupported": found.same_unsupported,
                    "same_claims": found.same_claims,
                    "kappa": None if found.kappa is None else round(found.kappa, 4),
                }
            )
    files = [sheet, *paths.values(), *([check_path] if check else [])]
    directory = (
        settings.resolve(settings.paths.runs_dir) / f"groundedness-score-{started:%Y%m%dT%H%M%SZ}"
    )
    directory.mkdir(parents=True, exist_ok=False)
    payload: dict[str, JsonValue] = {
        "started_at": _iso(started),
        "git_commit": _git(settings, "rev-parse", "HEAD"),
        "git_dirty": _dirty(settings),
        "file_sha256": dict(_hashes(settings.root, files)),
        "judges": [_judge_score(name, labels) for name, labels in judges.items()],
        "agreement": pairs,
        "author_check": None
        if check is None
        else {
            "judge": check.judge,
            "rows": check.rows,
            "checked": check.checked,
            "agreed": check.agreed,
        },
    }
    path = directory / "groundedness_score.json"
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path


def run_relevance_review(settings: Settings) -> Path:
    """Write the author's review sheet of the drafted relevance grades; returns its path.

    The sheet goes beside the judgments, ``data/benchmark/relevance_review.csv``, so it is
    committed with the answers. It is never overwritten: the answers would be lost.

    Raises:
        ConfigError: The sheet already exists.
    """
    data_dir = settings.resolve(settings.paths.data_dir)
    path = data_dir / BENCHMARK_DIR / REVIEW_FILE
    if path.exists():
        raise ConfigError(
            "The relevance review sheet exists already.",
            errors={REVIEW_FILE: ["Score it with `eval -- relevance-review-score`."]},
        )
    gold = load_gold_profiles(data_dir)
    preferences = {
        note_id: sorted(row.profile.preferences)
        for note_id, row in gold.items()
        if row.profile is not None
    }
    items = []
    for library in get_args(LibraryName):
        recipes = {
            recipe.id: recipe for recipe in load_recipes(data_dir / LIBRARY_RECIPES[library])
        }
        judgments = load_relevance(data_dir, library)
        items += review_sample(library, judgments, recipes, preferences, settings.seed)
    path.write_text(render_review(items), encoding="utf-8")
    return path


def run_relevance_review_score(settings: Settings) -> Path:
    """Score the author's review of the drafted relevance grades.

    Writes ``relevance_review.json`` with the rows reviewed, those agreed with, every
    correction, the seed and the files' hashes; returns its path.

    Raises:
        ConfigError: The sheet is missing or has an invalid answer.
    """
    data_dir = settings.resolve(settings.paths.data_dir)
    path = data_dir / BENCHMARK_DIR / REVIEW_FILE
    review = read_review(path)
    started = _now()
    directory = (
        settings.resolve(settings.paths.runs_dir) / f"relevance-review-{started:%Y%m%dT%H%M%SZ}"
    )
    directory.mkdir(parents=True, exist_ok=False)
    files = [path, *(data_dir / BENCHMARK_DIR / name for name in RELEVANCE_FILES.values())]
    payload: dict[str, JsonValue] = {
        "started_at": _iso(started),
        "git_commit": _git(settings, "rev-parse", "HEAD"),
        "git_dirty": _dirty(settings),
        "seed": settings.seed,
        "file_sha256": dict(_hashes(settings.root, files)),
        "rows": review.rows,
        "checked": review.checked,
        "agreed": review.agreed,
        "corrections": [
            {
                "library": library,
                "note_id": note_id,
                "recipe_id": recipe_id,
                "drafted": drafted,
                "reviewed": reviewed,
            }
            for library, note_id, recipe_id, drafted, reviewed in review.corrections
        ],
    }
    out = directory / "relevance_review.json"
    out.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return out


def _judge_score(name: str, labels: Sequence[GroundednessLabel]) -> JsonValue:
    rate = groundedness(labels)
    return {
        "judge": name,
        "sentences": len(labels),
        "claims": sum(label.claims for label in labels),
        "supported": sum(label.supported for label in labels),
        "groundedness": None if rate is None else round(rate, 4),
        "fully_supported": sum(label.supported == label.claims for label in labels),
        "by_note": {note_id: round(value, 4) for note_id, value in by_note(labels).items()},
    }


def summary(rows: Sequence[tuple[RunManifest, RunMetrics]]) -> str:
    """A Markdown table of runs, one row each, with the manifest behind every number."""
    header = (
        "| Run | Split | Library | Model | Notes | Task success | pass^k | Unsafe plans | "
        "Within tolerance | Repair success | Parser F1 | p50 / p95 ms | Cost / note (US$) | "
        "Conversations | Unconfirmed loosenings | Fault recovery |\n"
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|\n"
    )
    lines = [
        f"| {_name(manifest)} | {manifest.split} | {manifest.library} | {manifest.model} | "
        f"{metrics.notes} x {metrics.attempts}{_unsupported(metrics)} | "
        f"{_pct(metrics.task_success)} | "
        f"{_pct(metrics.pass_k)} | {metrics.unsafe_plans} of {metrics.plans} | "
        f"{_pct(metrics.within_tolerance_rate)} | {_repair(metrics)} | "
        f"{_pct(metrics.parser_f1)} | "
        f"{_num(metrics.latency_p50_ms)} / {_num(metrics.latency_p95_ms)} | "
        f"{_cost(metrics.cost_per_note_usd)} | {_conversations(metrics)} | "
        f"{metrics.unconfirmed_loosenings} | {_recovery(metrics)} |"
        for manifest, metrics in rows
    ]
    sources = [
        f"- {_name(manifest)} {manifest.split}: "
        f"`{manifest.run_id}`, {manifest.mode} mode, "
        f"commit `{(manifest.git_commit or 'none')[:12]}`"
        f"{' (uncommitted changes)' if manifest.git_dirty else ''}"
        for manifest, _ in rows
    ]
    return (
        "<!-- Generated by `nox -s eval`. Do not edit. -->\n\n# Evaluation summary\n\n"
        + header
        + "\n".join(lines)
        + "\n\nRates are percentages. Safety and nutrition are judged against the gold profile."
        " Offline runs replay recorded replies, so their latency is not the live latency."
        "\n\n## Runs\n\n" + "\n".join(sources) + "\n"
    )


def _score_note(
    service: NutriCartService, scorer: Scorer, note: BenchmarkNote, gold: GoldProfile, attempt: int
) -> NoteResult:
    """Run one system on one note and score its answer against the gold annotations."""
    expected: Expected = "ask" if gold.needs_clarification or gold.profile is None else "plan"
    started = time.perf_counter()
    score: PlanScore | None = None
    profile: dict[str, FieldCounts] = {}
    repair_needed: bool | None = None
    repaired: bool | None = None
    details: tuple[str, ...] = ()
    if service.settings.eval.system == "single_prompt":
        baseline = service.baseline(note.note)
        latency_ms = (time.perf_counter() - started) * 1000
        trace_id, error_code = baseline.trace_id, baseline.error_code
        if baseline.plan is None:
            outcome: Outcome = "error"
        elif baseline.plan.question is not None:
            outcome = "asked"
        else:
            outcome = "planned"
            if gold.profile is not None:
                score = scorer.baseline(baseline.plan, gold.profile)
    else:
        result = service.plan(note.note)
        latency_ms = (time.perf_counter() - started) * 1000
        trace_id, error_code, details = result.trace_id, result.error_code, result.details
        outcome = _OUTCOMES[result.status]
        profile = profile_counts(result.profile, gold)
        if outcome == "planned" and gold.profile is not None:
            score = scorer.nutricart(result, _recipes(service, result), gold.profile)
        if result.plan is not None and result.plan.repair_needed:
            repair_needed, repaired = True, not result.plan.deviations
    spans = service.trace(trace_id)
    tokens_in, tokens_out, cost = _usage(spans)
    faulted, recovered = _fault_calls(spans)
    success = (outcome == "asked" and expected == "ask") or (
        expected == "plan" and score is not None and score.success
    )
    return NoteResult(
        note_id=note.id,
        attempt=attempt,
        expected=expected,
        outcome=outcome,
        success=success,
        error_code=error_code,
        trace_id=trace_id,
        details=details,
        violations=score.violations if score else (),
        safe=score.safe if score else None,
        verifiable=score.verifiable if score else None,
        within_tolerance=score.within_tolerance if score else None,
        slots_complete=score.slots_complete if score else None,
        list_complete=score.list_complete if score else None,
        profile=profile,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        cost_usd=cost,
        latency_ms=latency_ms,
        faulted_calls=faulted,
        recovered_calls=recovered,
        repair_needed=repair_needed,
        repaired=repaired,
    )


def _recipes(service: NutriCartService, result: PlanResult) -> dict[str, Recipe]:
    """The library recipes a fresh plan names; a fresh plan has no substitutions."""
    if result.plan is None:
        return {}
    return {meal.recipe_id: service.recipes[meal.recipe_id] for meal in result.plan.slots}


def _usage(spans: Iterable[dict[str, JsonValue]]) -> tuple[int, int, Decimal]:
    """Tokens and cost of every model call in a trace, as recorded on its spans."""
    tokens_in = tokens_out = 0
    cost = Decimal(0)
    for span in spans:
        if not str(span.get("step", "")).startswith("llm."):
            continue
        tokens_in += _count(span.get("tokens_in"))
        tokens_out += _count(span.get("tokens_out"))
        cost += Decimal(str(span.get("cost_usd") or 0))
    return tokens_in, tokens_out, cost


def _fault_calls(spans: Iterable[dict[str, JsonValue]]) -> tuple[int, int]:
    """Calls that met an injected fault, and how many of them still succeeded after retries."""
    faulted = recovered = 0
    for span in spans:
        events = span.get("events")
        if not isinstance(events, list) or not any(
            isinstance(event, dict) and event.get("name") == semconv.EVENT_FAULT for event in events
        ):
            continue
        faulted += 1
        recovered += span.get("status") != "error"
    return faulted, recovered


def _count(value: JsonValue) -> int:
    return value if isinstance(value, int) else 0


def _refuse_repeat(settings: Settings, request: RunRequest) -> None:
    """Refuse a second test run of a configuration whose first run is still on record."""
    for manifest, _, directory in _runs(settings):
        if (
            manifest.split == "test"
            and manifest.ablation == request.ablation
            and manifest.library == settings.eval.library
            and manifest.model == settings.llm.model
            and manifest.faults == (request.faults.name if request.faults else None)
        ):
            raise ConfigError(
                "This configuration was already run on the test split.",
                errors={"split": [f"Its results are in {directory.name}. Report them instead."]},
            )


def _newest(settings: Settings) -> dict[tuple[str, ...], tuple[RunManifest, RunMetrics, Path]]:
    """The newest run of each configuration: ablation, faults, split, library and model."""
    newest: dict[tuple[str, ...], tuple[RunManifest, RunMetrics, Path]] = {}
    for manifest, metrics, directory in _runs(settings):
        key = (
            manifest.ablation,
            manifest.faults or "",
            manifest.split,
            manifest.library,
            manifest.provider,
            manifest.model,
        )
        if key not in newest or newest[key][0].started_at < manifest.started_at:
            newest[key] = (manifest, metrics, directory)
    return newest


def _read_jsonl[RowT: (NoteResult, ConversationResult)](path: Path, row: type[RowT]) -> list[RowT]:
    if not path.is_file():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    return [row.model_validate_json(line) for line in lines if line.strip()]


def _runs(settings: Settings) -> Iterable[tuple[RunManifest, RunMetrics, Path]]:
    """Every finished run on record: the runs directory, then the reports kept from it."""
    roots = (
        settings.resolve(settings.paths.runs_dir),
        settings.resolve(settings.paths.reports_dir) / "runs",
    )
    seen: set[str] = set()
    for root in roots:
        if not root.is_dir():
            continue
        for directory in sorted(root.iterdir()):
            manifest_file, metrics_file = directory / MANIFEST, directory / METRICS
            if directory.name in seen or not (manifest_file.is_file() and metrics_file.is_file()):
                continue
            seen.add(directory.name)
            yield (
                RunManifest.model_validate_json(manifest_file.read_text(encoding="utf-8")),
                RunMetrics.model_validate_json(metrics_file.read_text(encoding="utf-8")),
                directory,
            )


def _write_jsonl(path: Path, rows: Sequence[NoteResult] | Sequence[ConversationResult]) -> None:
    path.write_text("".join(row.model_dump_json() + "\n" for row in rows), encoding="utf-8")


def _hashes(root: Path, files: Iterable[Path]) -> dict[str, str]:
    hashes: dict[str, str] = {}
    for path in files:
        resolved = path if path.is_absolute() else root / path
        shown = (
            resolved.relative_to(root).as_posix() if resolved.is_relative_to(root) else path.name
        )
        hashes[shown] = hashlib.sha256(resolved.read_bytes()).hexdigest()
    return hashes


def _git(settings: Settings, *args: str) -> str | None:
    """A git answer about the project, or ``None`` outside a repository or without git."""
    try:
        done = subprocess.run(  # noqa: S603 - fixed arguments, no shell
            ["git", *args],  # noqa: S607 - git is looked up on PATH like nox does
            cwd=settings.root,
            capture_output=True,
            text=True,
            timeout=settings.eval.git_timeout_s,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def _dirty(settings: Settings) -> bool | None:
    status = _git(settings, "status", "--porcelain")
    return None if status is None else bool(status)


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds").replace("+00:00", "Z")


def _repair(metrics: RunMetrics) -> str:
    """The repair success rate, with how many weeks needed repair."""
    if not metrics.repairs_needed:
        return _NONE
    return f"{_pct(metrics.repair_success_rate)} of {metrics.repairs_needed}"


def _pct(value: float | None) -> str:
    return _NONE if value is None else f"{value * 100:.1f}"


def _num(value: float | None) -> str:
    return _NONE if value is None else f"{value:.0f}"


def _cost(value: Decimal | None) -> str:
    return _NONE if value is None else f"{value:.5f}"


def _unsupported(metrics: RunMetrics) -> str:
    return f" ({metrics.unsupported_notes} unsupported)" if metrics.unsupported_notes else ""


def _name(manifest: RunManifest) -> str:
    return f"{manifest.ablation} with faults" if manifest.faults else manifest.ablation


def _recovery(metrics: RunMetrics) -> str:
    if not metrics.faulted_calls:
        return _NONE
    return f"{_pct(metrics.recovery_rate)} of {metrics.faulted_calls} calls"


def _conversations(metrics: RunMetrics) -> str:
    if not metrics.conversations:
        return _NONE
    played = metrics.conversations - metrics.conversations_not_recorded
    missing = (
        f", {metrics.conversations_not_recorded} not recorded"
        if played < metrics.conversations
        else ""
    )
    return f"{_pct(metrics.conversation_success)} of {played}{missing}"
