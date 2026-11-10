# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Command line for the evaluation harness.

    uv run nox -s eval -- run --config config/ablations/A1.yaml --split dev
    uv run nox -s eval -- run --config config/ablations/A0.yaml --split dev --only dev-001
    uv run nox -s eval -- run --config config/ablations/A1.yaml --split dev --k 5
    uv run nox -s eval -- run --config config/ablations/A1.yaml --faults config/faults/eval.yaml
    uv run nox -s eval -- report
    uv run nox -s eval -- components --split dev   # hidden allergens and shopping lists
    uv run nox -s eval -- links --split dev     # the naive and hybrid linkers on gold links
    uv run nox -s eval -- ranking --split dev   # nDCG@10 and Recall@20 on both libraries
    uv run nox -s eval -- groundedness --split dev   # the explanation labelling sheet
    uv run nox -s eval -- groundedness-score    # each judge's labels, and their agreement
    uv run nox -s eval -- relevance-review      # the author's sample of the drafted grades
    uv run nox -s eval -- relevance-review-score
    uv run nox -s eval -- taxonomy --split dev  # 30 sampled A1 failures, for labelling
    uv run nox -s eval -- taxonomy-score --split dev   # the rules' and judges' categories

``run`` names the ablation after its config file (``A1.yaml`` is A1) and prints the run's
directory. The ablation and fault files outrank the environment, as the demo's fault toggle
does (ADR-045), so ``.env`` cannot override what a run measures. Progress goes to standard
error by note id only, never note text.
"""

import argparse
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final, get_args

from nutricart.config import load_settings
from nutricart.domain.errors import ConfigError
from nutricart.domain.models import Split
from nutricart.evaluation.runner import (
    RunRequest,
    report,
    run,
    run_components,
    run_grid,
    run_groundedness,
    run_groundedness_score,
    run_links,
    run_ranking,
    run_relevance_review,
    run_relevance_review_score,
    run_taxonomy,
    run_taxonomy_score,
)
from nutricart.observability.logging import configure_logging
from nutricart.observability.redaction import Redactor

_ABLATION: Final = re.compile(r"^A[0-9]{1,2}$")
# The bound EvalSettings.attempts validates.
_MAX_K: Final = 20


def main(argv: Sequence[str] | None = None) -> int:
    """Run an evaluation or build the report; 0 on success, 2 on a configuration error."""
    parser = argparse.ArgumentParser(prog="nutricart.evaluation", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run_parser = commands.add_parser("run", help="run one configuration over one split")
    run_parser.add_argument("--config", type=Path, required=True, help="an ablation file")
    run_parser.add_argument("--split", choices=get_args(Split), default="dev")
    run_parser.add_argument(
        "--only", action="append", default=[], help="a note or conversation id (dev only)"
    )
    run_parser.add_argument(
        "--k", type=int, choices=range(1, _MAX_K + 1), metavar="K", help="attempts per note"
    )
    run_parser.add_argument("--faults", type=Path, help="a fault file, for a fault run")
    commands.add_parser("report", help="gather the newest run of each configuration")
    grid_parser = commands.add_parser("grid", help="plan the profile grid and judge it")
    grid_parser.add_argument("--limit", type=int, default=None)
    components_parser = commands.add_parser("components", help="score the checker and lists")
    components_parser.add_argument("--split", choices=get_args(Split), default="dev")
    links_parser = commands.add_parser("links", help="score the linkers on the gold links")
    links_parser.add_argument("--split", choices=get_args(Split), default="dev")
    ranking_parser = commands.add_parser("ranking", help="score the ranking on relevance")
    ranking_parser.add_argument("--split", choices=get_args(Split), default="dev")
    sheet_parser = commands.add_parser("groundedness", help="write the labelling sheet")
    sheet_parser.add_argument("--split", choices=get_args(Split), default="dev")
    commands.add_parser("groundedness-score", help="score the judges' labels of the sheet")
    commands.add_parser("relevance-review", help="write the relevance review sheet")
    commands.add_parser("relevance-review-score", help="score the relevance review")
    taxonomy_parser = commands.add_parser("taxonomy", help="sample failures for labelling")
    taxonomy_parser.add_argument("--split", choices=get_args(Split), default="dev")
    taxonomy_parser.add_argument("--ablation", default="A1", help="whose failures, such as A1")
    score_parser = commands.add_parser("taxonomy-score", help="score the judges' taxonomy labels")
    score_parser.add_argument("--split", choices=get_args(Split), default="dev")
    score_parser.add_argument("--ablation", default="A1", help="whose failures, such as A1")
    args = parser.parse_args(argv)

    try:
        if args.command == "report":
            settings = load_settings()
            sys.stdout.write(f"{report(settings)}\n")
            return 0
        if args.command == "grid":
            settings = load_settings(mode="offline")
            sys.stdout.write(f"{run_grid(settings, limit=args.limit)}\n")
            return 0
        if args.command == "components":
            settings = load_settings(mode="offline")
            sys.stdout.write(f"{run_components(settings, args.split)}\n")
            return 0
        if args.command == "links":
            settings = load_settings(mode="offline")
            sys.stdout.write(f"{run_links(settings, args.split)}\n")
            return 0
        if args.command == "ranking":
            settings = load_settings(mode="offline")
            sys.stdout.write(f"{run_ranking(settings, args.split)}\n")
            return 0
        if args.command == "taxonomy":
            settings = load_settings()
            sys.stdout.write(f"{run_taxonomy(settings, args.split, args.ablation)}\n")
            return 0
        if args.command == "taxonomy-score":
            if not _ABLATION.match(args.ablation):
                raise ConfigError(
                    "The ablation is invalid.", errors={"ablation": ["Use a name such as A1."]}
                )
            settings = load_settings(mode="offline")
            sys.stdout.write(f"{run_taxonomy_score(settings, args.split, args.ablation)}\n")
            return 0
        if args.command == "relevance-review":
            settings = load_settings(mode="offline")
            sys.stdout.write(f"{run_relevance_review(settings)}\n")
            return 0
        if args.command == "relevance-review-score":
            settings = load_settings(mode="offline")
            sys.stdout.write(f"{run_relevance_review_score(settings)}\n")
            return 0
        if args.command == "groundedness-score":
            settings = load_settings(mode="offline")
            sys.stdout.write(f"{run_groundedness_score(settings)}\n")
            return 0
        if args.command == "groundedness":
            settings = load_settings(mode="offline")
            sys.stdout.write(f"{run_groundedness(settings, args.split)}\n")
            return 0
        ablation = args.config.stem
        if not _ABLATION.match(ablation):
            raise ConfigError(
                "An ablation file is named after its ablation.",
                errors={"config": ["Name it like A1.yaml."]},
            )
        files = (args.config, *([args.faults] if args.faults else []))
        # Forced, so a value left in .env cannot quietly undo the ablation being measured.
        settings = load_settings(forced=files)
        if args.k is not None:
            settings = settings.model_copy(
                update={"eval": settings.eval.model_copy(update={"attempts": args.k})}
            )
        configure_logging(
            settings.logging.level,
            redactor=Redactor(settings.secret_values()),
            static_fields={"service": "nutricart-eval", "mode": settings.mode},
        )
        directory = run(
            settings,
            RunRequest(
                ablation=ablation,
                config_files=files,
                split=args.split,
                only=frozenset(args.only),
                faults=args.faults,
            ),
            progress=_progress,
        )
    except ConfigError as exc:
        sys.stderr.write(f"{exc.message}\n")
        for name, messages in exc.errors.items():
            sys.stderr.write(f"  {name}: {'; '.join(messages)}\n")
        return 2
    sys.stdout.write(f"{directory}\n")
    return 0


def _progress(step: str) -> None:
    sys.stderr.write(f"{step}\n")
    sys.stderr.flush()


if __name__ == "__main__":
    sys.exit(main())
