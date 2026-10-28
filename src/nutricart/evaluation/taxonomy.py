# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The failure taxonomy's sample: failures drawn from finished runs, for labelling by hand.

A failure is a supported note attempt that did not succeed, or a played conversation that
did not reach its gold final state. The sample is drawn with the project seed, so the same
runs always give the same rows. Each row carries the symptoms the scorer recorded; the
person labelling it names the cause in ``category`` from :data:`CATEGORIES`, following the
protocol in the benchmark data card.
"""

import csv
import io
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from nutricart.determinism import derive_rng
from nutricart.domain.models import ConversationResult, NoteResult

# The plan's sample (PROJECT_PLAN.md, section 5); not a tunable.
FAILURES: Final = 30
CATEGORIES: Final = (
    "parse",
    "clarification",
    "retrieval",
    "safety",
    "nutrition",
    "shopping",
    "agent",
    "provider",
    "library",
    "other",
)
SHEET_COLUMNS: Final = (
    "run_id",
    "kind",
    "case_id",
    "attempt",
    "outcome",
    "error_code",
    "symptoms",
    "trace_id",
    "category",
    "comment",
)


@dataclass(frozen=True, slots=True)
class Failure:
    """One failed note attempt or conversation, and the run it came from."""

    run_id: str
    result: NoteResult | ConversationResult


def failures(
    run_id: str, notes: Sequence[NoteResult], conversations: Sequence[ConversationResult]
) -> list[Failure]:
    """Every failure in one run: failed supported notes, then failed played conversations."""
    found = [Failure(run_id, item) for item in notes if item.supported and not item.success]
    found += [Failure(run_id, item) for item in conversations if item.recorded and not item.success]
    return found


def sample(pool: Sequence[Failure], seed: int) -> list[Failure]:
    """At most :data:`FAILURES` failures, drawn with ``seed``, in the pool's order."""
    if len(pool) <= FAILURES:
        return list(pool)
    chosen = sorted(derive_rng(seed, "taxonomy").sample(range(len(pool)), FAILURES))
    return [pool[index] for index in chosen]


def symptoms(result: NoteResult | ConversationResult) -> str:
    """What the scorer saw go wrong, in a few words a labeller can check against the trace."""
    if isinstance(result, ConversationResult):
        failed = [name for name, passed in sorted(result.checks.items()) if not passed]
        parts = [f"failed check: {name}" for name in failed]
        if result.unconfirmed_loosenings:
            parts.append(f"{result.unconfirmed_loosenings} unconfirmed loosening(s)")
        return "; ".join(parts) or "not approved"
    parts = []
    if result.expected == "ask" and result.outcome != "asked":
        parts.append(f"{result.outcome}, but the note needs a question")
    elif result.expected == "plan" and result.outcome != "planned":
        parts.append(f"{result.outcome}, but the note can be planned")
    parts += [
        f"{violation.rule}: {violation.ingredient} in {violation.recipe_id}"
        for violation in result.violations
    ]
    checks = (
        (result.verifiable, "a food the knowledge graph does not know"),
        (result.within_tolerance, "nutrition outside tolerance"),
        (result.slots_complete, "meals missing"),
        (result.list_complete, "shopping list incomplete"),
    )
    parts += [text for passed, text in checks if passed is False]
    return "; ".join(parts) or "unsuccessful"


def render_sheet(sampled: Sequence[Failure]) -> str:
    """One CSV row per sampled failure, with empty ``category`` and ``comment`` columns."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(SHEET_COLUMNS)
    for failure in sampled:
        result = failure.result
        case: tuple[str, str, str, str]
        if isinstance(result, NoteResult):
            case = ("note", result.note_id, str(result.attempt), result.outcome)
            trace_id = result.trace_id or ""
        else:
            case = ("conversation", result.conversation_id, "", "")
            trace_id = ""
        error = result.error_code.value if result.error_code else ""
        writer.writerow((failure.run_id, *case, error, symptoms(result), trace_id, "", ""))
    return buffer.getvalue()
