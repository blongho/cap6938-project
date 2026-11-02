# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The failure taxonomy: failures drawn from finished runs, labelled by rules and judges.

A failure is a supported note attempt that did not succeed, or a played conversation that
did not reach its gold final state. The sample is drawn with the project seed, so the same
runs always give the same rows. Each row names the earliest step that went wrong in
``category``, one of :data:`CATEGORIES`, following the protocol in the benchmark data card.

Since ADR-053 a row is labelled by :func:`rule` when the scorer's own record settles it: a
provider error, a misread profile, a wrong ask-or-act choice, or a planned week's first
failed check. The other rows, such as an infeasible week, are labelled by judge models, one
file each (``taxonomy_<judge>.csv`` beside the sheet), from the note, the symptoms and the
system's own reasons shown on the row.
"""

import csv
import io
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from nutricart.determinism import derive_rng
from nutricart.domain.errors import ConfigError, ErrorCode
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
    "note",
    "profile_errors",
    "details",
    "rule",
    "category",
    "comment",
)
SHEET_FILE: Final = "sheet.csv"
# An external call that failed after its retries, or a replay with no recording.
PROVIDER_CODES: Final = frozenset(
    {
        ErrorCode.EXTERNAL_SERVICE_ERROR,
        ErrorCode.EXTERNAL_TIMEOUT,
        ErrorCode.EXTERNAL_RATE_LIMITED,
        ErrorCode.EXTERNAL_UNAVAILABLE,
        ErrorCode.EXTERNAL_MALFORMED_RESPONSE,
        ErrorCode.CACHE_MISS,
        ErrorCode.RATE_LIMITED,
    }
)
_JUDGE_PREFIX: Final = "taxonomy_"
# The columns a judge copies from the sheet and must leave unchanged.
_FIXED: Final = SHEET_COLUMNS[:12]
_INVALID: Final = "The taxonomy labels are invalid. Each entry in errors names a row."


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


def profile_errors(result: NoteResult) -> tuple[str, ...]:
    """The profile fields the system read differently from the gold profile.

    Empty when either side has no facts: a note whose gold profile is a question, or a run
    that returned no profile, says nothing about the parser.
    """
    counts = result.profile.values()
    if not any(item.gold for item in counts) or not any(item.predicted for item in counts):
        return ()
    return tuple(
        f"{field}: {item.correct} of {item.gold} right, {item.predicted} read"
        for field, item in sorted(result.profile.items())
        if not item.correct == item.gold == item.predicted
    )


def rule(result: NoteResult | ConversationResult) -> str | None:
    """The category the scorer's record settles, by the earliest step; ``None`` if it does not.

    Steps are taken in pipeline order, so a misread profile is ``parse`` whatever followed
    from it. An infeasible week, an unknown food, a missing meal or a conversation that
    ended in an error other than a provider's are left to the judges, because the record
    does not say which step caused them.
    """
    if result.error_code in PROVIDER_CODES:
        return "provider"
    if isinstance(result, ConversationResult):
        return "agent" if result.error_code is None else None
    if result.error_code is ErrorCode.PARSE_FAILED or profile_errors(result):
        return "parse"
    if result.outcome != "error" and (result.expected == "ask") != (result.outcome == "asked"):
        return "clarification"
    if result.outcome != "planned":
        return None
    if result.violations or result.safe is False:
        return "safety"
    if result.verifiable is False or result.slots_complete is False:
        return None
    if result.within_tolerance is False:
        return "nutrition"
    if result.list_complete is False:
        return "shopping"
    return None


def render_sheet(sampled: Sequence[Failure], notes: Mapping[str, str]) -> str:
    """One CSV row per sampled failure, ``rule`` filled where it applies, labels empty.

    ``notes`` maps a note id to its text, shown so a judge reads what the system read.
    """
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(SHEET_COLUMNS)
    for failure in sampled:
        result = failure.result
        case: tuple[str, str, str, str]
        if isinstance(result, NoteResult):
            case = ("note", result.note_id, str(result.attempt), result.outcome)
            trace_id = result.trace_id or ""
            evidence = ("\n".join(profile_errors(result)), "\n".join(result.details))
        else:
            case = ("conversation", result.conversation_id, "", "")
            trace_id = ""
            evidence = ("", "")
        error = result.error_code.value if result.error_code else ""
        writer.writerow(
            (
                failure.run_id,
                *case,
                error,
                symptoms(result),
                trace_id,
                notes.get(result.note_id, ""),
                *evidence,
                rule(result) or "",
                "",
                "",
            )
        )
    return buffer.getvalue()


def judge_files(directory: Path) -> dict[str, Path]:
    """Each judge's labelled file in ``directory``, by judge name (``taxonomy_<judge>.csv``)."""
    return {
        path.stem.removeprefix(_JUDGE_PREFIX): path
        for path in sorted(directory.glob(f"{_JUDGE_PREFIX}*.csv"))
    }


@dataclass(frozen=True, slots=True)
class Labels:
    """One judge's file read against the sheet: each row's category, and who gave it.

    ``categories`` holds the rule's category where the sheet has one, otherwise the judge's.
    ``judged`` holds the judge's own categories, for the rows without a rule only.
    """

    case_ids: tuple[str, ...]
    categories: tuple[str, ...]
    judged: tuple[str | None, ...]


def read_labels(path: Path, sheet: Path) -> Labels:
    """Read a judge's file: a category on every row without a rule, none on the others.

    The file must hold the sheet's rows in its order with the copied columns unchanged, so
    a judge cannot have dropped, reordered or rewritten one, nor overruled a rule.

    Raises:
        ConfigError: The file is missing, differs from the sheet, or a category is missing,
            unknown or set on a row the rules labelled. Errors name the spreadsheet row.
    """
    rows, original = _rows(path), _rows(sheet)
    if len(rows) != len(original):
        raise ConfigError(
            _INVALID,
            errors={path.name: [f"It has {len(rows)} rows; the sheet has {len(original)}."]},
        )
    errors: dict[str, list[str]] = {}
    categories: list[str] = []
    judged: list[str | None] = []
    # Numbered as a spreadsheet shows them: the header is row 1.
    for number, (row, source) in enumerate(zip(rows, original, strict=True), start=2):
        line = f"{path.name} row {number}"
        if any(row.get(key) != source[key] for key in _FIXED):
            errors[line] = ["It differs from the sheet outside the label columns."]
            continue
        given = (row.get("category") or "").strip().lower()
        if source["rule"]:
            if given not in {"", source["rule"]}:
                errors[line] = ["The rules labelled this row; leave category empty."]
            categories.append(source["rule"])
            judged.append(None)
        elif given in CATEGORIES:
            categories.append(given)
            judged.append(given)
        else:
            errors[line] = [f"Write one of: {', '.join(CATEGORIES)}."]
    if errors:
        raise ConfigError(_INVALID, errors=errors)
    return Labels(
        case_ids=tuple(row["case_id"] for row in original),
        categories=tuple(categories),
        judged=tuple(judged),
    )


def _rows(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        raise ConfigError(_INVALID, errors={path.name: ["The file does not exist."]})
    # utf-8-sig: a spreadsheet saving as UTF-8 may add a byte-order mark.
    return list(csv.DictReader(io.StringIO(path.read_text(encoding="utf-8-sig"))))


def counts(labels: Labels) -> dict[str, int]:
    """Failures per category, every category listed, in :data:`CATEGORIES` order."""
    found = Counter(labels.categories)
    return {category: found[category] for category in CATEGORIES}


def examples(labels: Labels) -> dict[str, str]:
    """The first case of each category that has one, for the report's example column."""
    first: dict[str, str] = {}
    for case_id, category in zip(labels.case_ids, labels.categories, strict=True):
        first.setdefault(category, case_id)
    return {category: first[category] for category in CATEGORIES if category in first}


@dataclass(frozen=True, slots=True)
class Agreement:
    """How two judges' categories compare on the rows without a rule.

    ``kappa`` is Cohen's kappa over the categories, ``None`` when there is no row or chance
    alone would explain every agreement.
    """

    rows: int
    same: int
    kappa: float | None


def agreement(first: Labels, second: Labels) -> Agreement:
    """Compare two judges' files of the same sheet."""
    pairs = [
        (a, b) for a, b in zip(first.judged, second.judged, strict=True) if a is not None and b
    ]
    count = len(pairs)
    same = sum(a == b for a, b in pairs)
    kappa: float | None = None
    if count:
        left, right = Counter(a for a, _ in pairs), Counter(b for _, b in pairs)
        chance = sum(left[key] * right[key] for key in CATEGORIES) / count**2
        kappa = (same / count - chance) / (1 - chance) if chance < 1 else None
    return Agreement(rows=count, same=same, kappa=kappa)
