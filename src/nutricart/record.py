# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Records the live responses that offline mode replays.

Run it through nox, which selects cached mode, points writes at the committed fixtures and
paces calls for the provider's free plan::

    uv run nox -s record -- --split dev

Each note's outcome is printed by note id only. The fixtures it writes contain model
replies, never keys: credentials travel in request headers, which are not recorded.
"""

import argparse
import sys
from collections.abc import Sequence
from typing import get_args

from nutricart.benchmark import load_notes
from nutricart.config import IntakeSettings, LlmSettings, load_settings
from nutricart.domain.errors import ExternalServiceError, NutriCartError
from nutricart.domain.models import Split
from nutricart.observability.logging import configure_logging
from nutricart.observability.redaction import Redactor
from nutricart.service import NutriCartService
from nutricart.yamlio import read_mapping

_UNREADABLE = "config/base.yaml could not be read."


def main(argv: Sequence[str] | None = None) -> int:
    """Parse every benchmark note of a split live, recording the replies.

    Returns:
        0 when every note was recorded, 1 when a provider call failed, 2 when the process
        was not started for recording.
    """
    parser = argparse.ArgumentParser(prog="nutricart.record", description=__doc__)
    parser.add_argument("--split", choices=[*get_args(Split), "all"], default="dev")
    args = parser.parse_args(argv)

    settings = load_settings()
    if not settings.cache.record_fixtures:
        sys.stderr.write("Start the recorder with `uv run nox -s record`.\n")
        return 2
    base = read_mapping(
        settings.root / "config" / "base.yaml", shown="config/base.yaml", message=_UNREADABLE
    )
    defaults = (
        LlmSettings.model_validate(base["llm"]),
        IntakeSettings.model_validate(base["intake"]),
    )
    if (settings.llm, settings.intake) != defaults:
        sys.stderr.write(
            "Warning: the LLM or intake settings differ from config/base.yaml. Offline mode "
            "only replays replies recorded with the committed defaults.\n"
        )
    configure_logging(
        settings.logging.level,
        redactor=Redactor(settings.secret_values()),
        static_fields={"service": "nutricart-record", "mode": settings.mode},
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


if __name__ == "__main__":
    raise SystemExit(main())
