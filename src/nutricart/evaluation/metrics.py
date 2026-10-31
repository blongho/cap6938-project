# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Turns per-note and per-conversation results into the figures a run reports."""

import math
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from decimal import Decimal
from typing import get_args

from nutricart.domain.models import (
    ConversationResult,
    FieldCounts,
    NoteResult,
    Outcome,
    RunMetrics,
)


def run_metrics(
    notes: Sequence[NoteResult], conversations: Sequence[ConversationResult], attempts: int
) -> RunMetrics:
    """Aggregate one run. Every rate divides by what it is about, and is ``None`` without it."""
    plans = [item for item in notes if item.outcome == "planned"]
    scored = [item for item in plans if item.within_tolerance is not None]
    supported = [item for item in notes if item.supported]
    by_note: dict[str, list[bool]] = {}
    for item in supported:
        by_note.setdefault(item.note_id, []).append(item.success)
    fields = _sum_counts(item.profile for item in notes)
    precision, recall, f1 = _prf(fields.values())
    played = [item for item in conversations if item.recorded]
    approved = [item.actions_to_approval for item in played if item.actions_to_approval is not None]
    turns = sum(item.turns for item in played)
    latencies = sorted(item.latency_ms for item in notes)
    faulted = sum(item.faulted_calls for item in notes)
    repairs = [item for item in notes if item.repair_needed]
    return RunMetrics(
        notes=len({item.note_id for item in notes}),
        attempts=attempts,
        unsupported_notes=len({item.note_id for item in notes if not item.supported}),
        outcomes={
            outcome: count
            for outcome in get_args(Outcome)
            if (count := Counter(item.outcome for item in notes)[outcome])
        },
        task_success=_rate(sum(item.success for item in supported), len(supported)),
        pass_k=_rate(sum(all(runs) for runs in by_note.values()), len(by_note)),
        plans=len(plans),
        unsafe_plans=sum(item.safe is False for item in plans),
        unverifiable_plans=sum(item.verifiable is False for item in plans),
        safe_plan_rate=_rate(
            sum(bool(item.safe and item.verifiable) for item in plans), len(plans)
        ),
        nutrition_unscored=len(plans) - len(scored),
        within_tolerance_rate=_rate(
            sum(bool(item.within_tolerance) for item in scored), len(scored)
        ),
        slots_complete_rate=_rate(sum(bool(item.slots_complete) for item in plans), len(plans)),
        list_complete_rate=_rate(sum(bool(item.list_complete) for item in plans), len(plans)),
        parser_precision=precision,
        parser_recall=recall,
        parser_f1=f1,
        parser_fields={name: _prf([counts])[2] for name, counts in sorted(fields.items())},
        latency_p50_ms=_percentile(latencies, 50),
        latency_p95_ms=_percentile(latencies, 95),
        tokens_per_note=_rate(sum(item.tokens_in + item.tokens_out for item in notes), len(notes)),
        cost_per_note_usd=(
            sum((item.cost_usd for item in notes), Decimal(0)) / len(notes) if notes else None
        ),
        conversations=len(conversations),
        conversations_not_recorded=len(conversations) - len(played),
        conversation_success=_rate(sum(item.success for item in played), len(played)),
        actions_to_approval=_rate(sum(approved), len(approved)),
        ask_or_act_accuracy=_rate(sum(item.expectations for item in played), turns),
        scope_accuracy=_rate(sum(item.scopes for item in played), turns),
        unconfirmed_loosenings=sum(item.unconfirmed_loosenings for item in played),
        faulted_calls=faulted,
        recovery_rate=_rate(sum(item.recovered_calls for item in notes), faulted),
        repairs_needed=len(repairs),
        repair_success_rate=_rate(sum(bool(item.repaired) for item in repairs), len(repairs)),
    )


def _sum_counts(profiles: Iterable[Mapping[str, FieldCounts]]) -> dict[str, FieldCounts]:
    totals: dict[str, FieldCounts] = {}
    for profile in profiles:
        for name, counts in profile.items():
            current = totals.get(name, FieldCounts(correct=0, predicted=0, gold=0))
            totals[name] = FieldCounts(
                correct=current.correct + counts.correct,
                predicted=current.predicted + counts.predicted,
                gold=current.gold + counts.gold,
            )
    return totals


def _prf(counts: Iterable[FieldCounts]) -> tuple[float | None, float | None, float | None]:
    """Micro-averaged precision, recall and F1 over field counts."""
    items = list(counts)
    correct = sum(item.correct for item in items)
    precision = _rate(correct, sum(item.predicted for item in items))
    recall = _rate(correct, sum(item.gold for item in items))
    if precision is None or recall is None:
        return precision, recall, None
    f1 = 0.0 if precision + recall == 0 else 2 * precision * recall / (precision + recall)
    return precision, recall, f1


def _rate(part: float, whole: float) -> float | None:
    return part / whole if whole else None


def _percentile(ordered: Sequence[float], percent: int) -> float | None:
    """The nearest-rank percentile of an ascending sequence."""
    if not ordered:
        return None
    rank = max(1, math.ceil(percent / 100 * len(ordered)))
    return ordered[rank - 1]
