# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Revision sessions: plan versions, diffs, pending confirmations, and nothing that persists.

A session holds every version of one client's plan, what changed between them, loosenings
waiting for the dietitian, and the conversation. It lives in memory only, in a bounded store
that drops the oldest session first: keeping client profiles or plan history would mean
handling real health information. "Add to note" is the way to keep a revision: it returns the
intake note with the agreed changes appended, for the dietitian's own records.
"""

import threading
import uuid
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Final

from nutricart.domain.errors import NotFound
from nutricart.domain.models import (
    ClientProfile,
    ConversationTurn,
    MealChange,
    MealRef,
    MealType,
    PatternQuestion,
    PendingConfirmation,
    PlanDiff,
    PlanEdits,
    PlannedMeal,
    PlanResult,
    PlanVersion,
    ReviewFlag,
    SessionView,
)

DAY_NAMES: Final = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_GONE: Final = "The revision session has ended. Generate the plan again to start a new one."


def meal_name(day: int, slot: str) -> str:
    """How a meal is named to people: "Tuesday dinner"."""
    return f"{DAY_NAMES[day - 1]} {slot}"


@dataclass
class RevisionSession:
    """One client's plan under revision. Callers hold ``lock`` while they change it.

    ``changes`` lists every agreed change in words, for "add to note". ``asked`` holds the
    foods a pattern question already suggested, so none is suggested twice.
    """

    id: str
    note: str | None
    profile: ClientProfile
    versions: list[PlanVersion]
    edits: PlanEdits = field(default_factory=PlanEdits)
    pending: list[PendingConfirmation] = field(default_factory=list)
    conversation: list[ConversationTurn] = field(default_factory=list)
    changes: list[str] = field(default_factory=list)
    reviewed: set[MealRef] = field(default_factory=set)
    asked: set[str] = field(default_factory=set)
    pattern: PatternQuestion | None = None
    approved: bool = False
    counter: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)

    @property
    def current(self) -> PlanVersion:
        """The latest version."""
        return self.versions[-1]

    @property
    def meals(self) -> Mapping[tuple[int, MealType], PlannedMeal]:
        """The current week's meals by day and slot; empty when the version has no plan."""
        plan = self.current.result.plan
        return {(meal.day, meal.slot): meal for meal in plan.slots} if plan else {}

    def next_number(self) -> int:
        """A number unique within the session, for pending ids and recipe variants."""
        self.counter += 1
        return self.counter

    def add_version(self, result: PlanResult, cause: str, edits: PlanEdits) -> PlanVersion:
        """Append a version, keep its meals as the starting point of the next re-plan.

        Every meal of the new week becomes fixed, so the next action changes only what it
        asks for. A lock survives only while its meal keeps the recipe it locked.
        """
        version = PlanVersion(
            number=len(self.versions) + 1,
            cause=cause,
            result=result,
            diff=plan_diff(self.current.result, result),
        )
        self.versions.append(version)
        if result.profile is not None:
            self.profile = result.profile
        meals = tuple(result.plan.slots) if result.plan is not None else ()
        planned = {(meal.day, meal.slot): meal.recipe_id for meal in meals}
        kept = {(meal.day, meal.slot): meal.recipe_id for meal in edits.fixed}
        locked = frozenset(
            ref
            for ref in edits.locked
            if planned.get((ref.day, ref.slot)) == kept.get((ref.day, ref.slot))
        )
        self.edits = edits.model_copy(update={"fixed": meals, "locked": locked, "wishes": ()})
        self.approved = False
        return version

    def view(self, flags: tuple[ReviewFlag, ...]) -> SessionView:
        """A snapshot for the interfaces."""
        return SessionView(
            id=self.id,
            note=self.note,
            versions=tuple(self.versions),
            pending=tuple(self.pending),
            flags=flags,
            locked=self.edits.locked,
            variants=self.edits.variants,
            conversation=tuple(self.conversation),
            pattern=self.pattern,
            approved=self.approved,
        )


def plan_diff(before: PlanResult, after: PlanResult) -> PlanDiff:
    """Meals, shopping-list items and the average day that differ between two results."""
    old = {(m.day, m.slot): m.recipe_id for m in before.plan.slots} if before.plan else {}
    new = {(m.day, m.slot): m.recipe_id for m in after.plan.slots} if after.plan else {}
    changes = tuple(
        MealChange(day=day, slot=slot, before=old.get((day, slot)), after=new.get((day, slot)))
        for day, slot in sorted(old.keys() | new.keys())
        if old.get((day, slot)) != new.get((day, slot))
    )
    old_items = (
        {item.name for item in before.shopping_list.items} if before.shopping_list else set()
    )
    new_items = {item.name for item in after.shopping_list.items} if after.shopping_list else set()
    return PlanDiff(
        meals=changes,
        items_added=tuple(sorted(new_items - old_items)),
        items_removed=tuple(sorted(old_items - new_items)),
        before=before.plan.totals if before.plan else None,
        after=after.plan.totals if after.plan else None,
    )


def note_with_changes(session: RevisionSession, today: date | None = None) -> str:
    """The intake note with every agreed change, and every open loosening, appended."""
    day = (today or datetime.now(UTC).date()).isoformat()
    lines = [f"- {change}" for change in session.changes] or ["- No changes."]
    lines += [f"- Waiting for confirmation: {item.summary}" for item in session.pending]
    note = (session.note or "").rstrip()
    heading = f"Revisions agreed with NutriCart on {day}:"
    return (
        f"{note}\n\n{heading}\n" + "\n".join(lines) + "\n"
        if note
        else f"{heading}\n" + "\n".join(lines) + "\n"
    )


class SessionStore:
    """Sessions in memory, at most ``capacity``, the least recently used dropped first."""

    def __init__(self, capacity: int, new_id: Callable[[], str] = lambda: uuid.uuid4().hex) -> None:
        """Create an empty store."""
        self._capacity = capacity
        self._new_id = new_id
        self._sessions: OrderedDict[str, RevisionSession] = OrderedDict()
        self._lock = threading.Lock()

    def create(self, note: str | None, result: PlanResult) -> RevisionSession:
        """Start a session from a plan result that has a profile."""
        if result.profile is None:
            raise ValueError("a session starts from a result with a profile")
        first = PlanVersion(number=1, cause="Proposed from the intake note.", result=result)
        session = RevisionSession(
            id=self._new_id(), note=note, profile=result.profile, versions=[first]
        )
        if result.plan is not None:
            session.edits = PlanEdits(fixed=tuple(result.plan.slots))
        with self._lock:
            self._sessions[session.id] = session
            while len(self._sessions) > self._capacity:
                self._sessions.popitem(last=False)
        return session

    def get(self, session_id: str) -> RevisionSession:
        """The session with this id.

        Raises:
            NotFound: No such session, or it was dropped to make room.
        """
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                raise NotFound(_GONE, errors={"session": ["No session has this id."]})
            self._sessions.move_to_end(session_id)
            return session
