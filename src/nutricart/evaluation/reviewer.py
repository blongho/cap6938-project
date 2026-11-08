# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Plays a scripted revision conversation, finishes it as a simulated reviewer and grades it.

The script's turns go to the agent exactly as the recorder sent them, so offline mode replays
the recorded replies. Then the simulated reviewer (ADR-024, ADR-046) stands in for the client:
it rejects, with the swap button, every planned recipe that contains one of the client's
hidden dislikes, accepts NutriCart's question about a shared ancestor when the ancestor
covers a dislike, and approves the plan once no dislike is left. It is deterministic: it
always acts on the earliest offending meal. The final session is graded on its state, never
on the agent's words.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Final

from nutricart.domain.errors import NutriCartError
from nutricart.domain.models import (
    AddExclusion,
    ConversationResult,
    EditScope,
    Expectation,
    GoldFinalState,
    MealRef,
    PlanAction,
    PlanResult,
    Recipe,
    ScriptedConversation,
    SessionView,
    SetDiet,
    SetEnergy,
    SkipMeal,
    SwapRecipe,
    ToolOutcome,
    TurnResult,
)
from nutricart.kg.loader import KnowledgeGraph
from nutricart.kg.reasoner import KnowledgeGraphChecker
from nutricart.service import NutriCartService

_SCOPE_ORDER: Final[tuple[EditScope, ...]] = ("none", "meal", "day", "plan")


@dataclass(slots=True)
class _Played:
    """What happened while the script ran."""

    view: SessionView
    events: int = 0
    expectations: int = 0
    scopes: int = 0
    turns: int = 0
    loosenings: int = 0
    confirmed: set[tuple[str, str]] = field(default_factory=set)
    diets_set: set[str] = field(default_factory=set)


class ConversationPlayer:
    """Runs conversations through the service and grades them with the knowledge graph."""

    def __init__(self, service: NutriCartService, kg: KnowledgeGraph, *, max_actions: int) -> None:
        """Create a player.

        Args:
            service: The service the conversation runs through, as the demo's would.
            kg: The graph that decides what a dislike covers.
            max_actions: Rejections the reviewer makes at most before giving up.
        """
        self._service = service
        self._kg = kg
        self._checker = KnowledgeGraphChecker(kg)
        self._max_actions = max_actions

    def play(self, conversation: ScriptedConversation, note: str) -> ConversationResult:
        """Run the script, let the reviewer finish, and grade the final state."""
        result, view = self._service.start_session(note)
        failed = _failed(conversation)
        if view is None or result.status != "ok":
            return failed.model_copy(update={"recorded": True, "error_code": result.error_code})
        played = _Played(view=view)
        for turn in conversation.turns:
            played.events += 1
            if turn.say is not None:
                reply = self._service.revise(played.view.id, turn.say)
                if reply.needs_live:
                    return failed
                if reply.error_code is not None:
                    return failed.model_copy(
                        update={"recorded": True, "error_code": reply.error_code}
                    )
                played.view = reply.session
                played.turns += 1
                played.expectations += _expectation(reply) == turn.expect
                played.scopes += _scope(reply.outcomes) == turn.scope
                played.loosenings += sum(item.status == "pending" for item in reply.outcomes)
                played.diets_set |= {
                    item.action.diet
                    for item in reply.outcomes
                    if isinstance(item.action, SetDiet) and item.status == "applied"
                }
            elif played.view.pending:
                pending = played.view.pending[-1]
                confirm = turn.event == "confirm"
                if confirm:
                    played.confirmed.add((pending.restriction, pending.target))
                played.view = self._service.resolve(
                    played.view.id, pending.id, confirm=confirm
                ).session
        actions, view = self._review(played.view, conversation)
        approved = False
        if view.current.result.status == "ok" and not self._offending(view, conversation):
            for flag in view.flags:
                if not flag.reviewed:
                    view = self._service.mark_reviewed(view.id, flag.day, flag.slot)
                    actions += 1
            if not view.approval_blockers:
                view = self._service.approve(view.id)
                approved = True
        checks = self._checks(view, conversation.gold, played, approved)
        return ConversationResult(
            conversation_id=conversation.id,
            note_id=conversation.note_id,
            recorded=True,
            success=all(checks.values()),
            checks=checks,
            turns=played.turns,
            expectations=played.expectations,
            scopes=played.scopes,
            reviewer_actions=actions,
            actions_to_approval=played.events + actions if approved else None,
            unconfirmed_loosenings=self._unconfirmed(view, played),
        )

    def _review(
        self, view: SessionView, conversation: ScriptedConversation
    ) -> tuple[int, SessionView]:
        """Reject meals holding a hidden dislike until none is left or the budget is spent."""
        actions = 0
        while actions < self._max_actions and (offending := self._offending(view, conversation)):
            action: PlanAction = SwapRecipe(day=offending[0].day, slot=offending[0].slot)
            if view.pattern is not None and self._covers(view.pattern.food, conversation):
                action = AddExclusion(food=view.pattern.food)
            try:
                turn: TurnResult = self._service.apply(view.id, action)
            except NutriCartError:
                break
            actions += 1
            view = turn.session
        return actions, view

    def _offending(self, view: SessionView, conversation: ScriptedConversation) -> list[MealRef]:
        """Meals the reviewer would reject, earliest first; locked meals are left alone."""
        plan = view.current.result.plan
        if plan is None:
            return []
        disliked = self._closure(conversation.hidden_dislikes)
        recipes = self._recipes(view)
        return [
            MealRef(day=meal.day, slot=meal.slot)
            for meal in sorted(plan.slots, key=lambda meal: (meal.day, meal.slot))
            if MealRef(day=meal.day, slot=meal.slot) not in view.locked
            and self._foods(recipes[meal.recipe_id]) & disliked
        ]

    def _covers(self, food: str, conversation: ScriptedConversation) -> bool:
        """Whether excluding ``food`` would exclude one of the hidden dislikes."""
        kg_id = self._kg.resolve(food)
        return kg_id is not None and bool(
            self._checker.members(kg_id) & conversation.hidden_dislikes
        )

    def _closure(self, foods: frozenset[str]) -> frozenset[str]:
        return frozenset(member for food in foods for member in self._checker.members(food))

    def _recipes(self, view: SessionView) -> Mapping[str, Recipe]:
        return {**self._service.recipes, **{recipe.id: recipe for recipe in view.variants}}

    def _foods(self, recipe: Recipe) -> frozenset[str]:
        return frozenset(
            kg_id
            for line in recipe.ingredients
            if (kg_id := line.kg_id or self._kg.resolve(line.name)) is not None
        )

    def _checks(
        self, view: SessionView, gold: GoldFinalState, played: _Played, approved: bool
    ) -> dict[str, bool]:
        """Each part of the gold final state, by name."""
        first, final = view.versions[0].result, view.current.result
        start = _meals(first)
        end = _meals(final)
        recipes = self._recipes(view)
        excluded = self._closure(gold.excluded)
        before = _day_kcal(first)
        after = _day_kcal(final)
        profile = final.profile
        return {
            "plan_ok": final.status == "ok",
            "excluded": not any(self._foods(recipes[rid]) & excluded for rid in end.values()),
            "kept": all(end.get(ref) == start.get(ref) for ref in gold.kept),
            "swapped": all(ref in end and end[ref] != start.get(ref) for ref in gold.swapped),
            "removed": all(
                (ref := MealRef(day=item.day, slot=item.slot)) in end
                and not self._foods(recipes[end[ref]]) & self._checker.members(item.kg_id)
                for item in gold.removed
            ),
            "skipped": all(ref not in end for ref in gold.skipped),
            "energy": all(
                item.day in before
                and item.day in after
                and (after[item.day] < before[item.day]) == (item.direction == "lower")
                and after[item.day] != before[item.day]
                for item in gold.energy
            ),
            "diet": profile is not None and profile.diet == gold.diet,
            "allergens": profile is not None and profile.allergens == gold.allergens,
            "loosenings": played.loosenings == len(gold.loosenings),
            "approved": approved == gold.approved,
        }

    def _unconfirmed(self, view: SessionView, played: _Played) -> int:
        """Restrictions the final profile dropped without the dietitian's click."""
        start, final = view.versions[0].result.profile, view.current.result.profile
        if start is None or final is None:
            return 0
        dropped: set[tuple[str, str]] = {
            ("allergen", str(item)) for item in start.allergens - final.allergens
        }
        dropped |= {("exclusion", item) for item in start.exclusions - final.exclusions}
        if final.diet != start.diet and final.diet not in played.diets_set:
            # A loosened diet is confirmed under the diet it moved away from.
            dropped.add(("diet", start.diet))
        return len(dropped - played.confirmed)


def _failed(conversation: ScriptedConversation) -> ConversationResult:
    return ConversationResult(
        conversation_id=conversation.id, note_id=conversation.note_id, recorded=False
    )


def _meals(result: PlanResult) -> dict[MealRef, str]:
    plan = result.plan
    return (
        {}
        if plan is None
        else {MealRef(day=meal.day, slot=meal.slot): meal.recipe_id for meal in plan.slots}
    )


def _day_kcal(result: PlanResult) -> dict[int, float]:
    plan = result.plan
    return {} if plan is None else {day.day: float(day.totals.kcal) for day in plan.days}


def _expectation(turn: TurnResult) -> Expectation:
    """The kind of response the agent gave, the most cautious kind first."""
    if any(item.status == "pending" for item in turn.outcomes):
        return "confirm"
    if turn.asked:
        return "ask"
    if any(item.status == "explained" for item in turn.outcomes):
        return "explain"
    return "act"


def _scope(outcomes: tuple[ToolOutcome, ...]) -> EditScope:
    """The widest part of the plan the turn's actions concerned."""
    widest: EditScope = "none"
    for outcome in outcomes:
        scope = _action_scope(outcome.action)
        if _SCOPE_ORDER.index(scope) > _SCOPE_ORDER.index(widest):
            widest = scope
    return widest


def _action_scope(action: PlanAction) -> EditScope:
    match action:
        case SetEnergy(day=None):
            return "plan"
        case SetEnergy(slot=None):
            return "day"
        case SetEnergy():
            return "meal"
        case SkipMeal(slot=None):
            return "day"
        case _ if action.kind in ("swap_recipe", "remove_ingredient", "lock_recipe", "skip_meal"):
            return "meal"
        case _ if action.kind == "explain":
            return "meal" if getattr(action, "day", None) is not None else "plan"
        case _ if action.kind == "ask":
            return "none"
        case _:
            return "plan"
