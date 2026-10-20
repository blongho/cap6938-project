# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""From the model's decision to a typed action, checked before anything runs.

The model answers with :class:`AgentDecision`, a flat object whose unused fields are null.
Each action needs some of those fields. A decision that lacks one, or names a day outside the
week, is not run: the model is told what was wrong and may try again within the turn's budget.
"""

from typing import Final

from pydantic import TypeAdapter, ValidationError

from nutricart.domain.models import AgentDecision, PlanAction

_ADAPTER: Final[TypeAdapter[PlanAction]] = TypeAdapter(PlanAction)
# For each action: the decision fields it requires, and the action field each decision field
# fills, required or not.
_FIELDS: Final[dict[str, tuple[frozenset[str], dict[str, str]]]] = {
    "swap_recipe": (frozenset({"day", "slot"}), {"day": "day", "slot": "slot", "text": "request"}),
    "remove_ingredient": (
        frozenset({"day", "slot", "food"}),
        {"day": "day", "slot": "slot", "food": "ingredient"},
    ),
    "add_exclusion": (frozenset({"food"}), {"food": "food"}),
    "set_diet": (frozenset({"diet"}), {"diet": "diet"}),
    "set_energy": (
        frozenset({"direction"}),
        {"day": "day", "slot": "slot", "direction": "direction"},
    ),
    "lock_recipe": (frozenset({"day", "slot"}), {"day": "day", "slot": "slot"}),
    "skip_meal": (frozenset({"day"}), {"day": "day", "slot": "slot"}),
    "explain": (frozenset(), {"day": "day", "slot": "slot", "food": "food"}),
    "ask": (frozenset({"text"}), {"text": "question"}),
    "relax": (
        frozenset({"restriction", "food"}),
        {"restriction": "restriction", "food": "target", "diet": "diet"},
    ),
}


class ActionError(ValueError):
    """A decision that cannot become an action; the message tells the model why."""


def to_action(decision: AgentDecision) -> PlanAction:
    """The typed action a decision asks for.

    Raises:
        ActionError: The decision is a reply, lacks a field its action needs, or gives a
            value the action does not accept.
    """
    if decision.action not in _FIELDS:
        raise ActionError(f"'{decision.action}' is not an action.")
    required, fields = _FIELDS[decision.action]
    values = decision.model_dump()
    missing = sorted(name for name in required if values[name] in (None, ""))
    if missing:
        raise ActionError(f"{decision.action} needs {', '.join(missing)}.")
    payload: dict[str, object] = {"kind": decision.action}
    payload.update(
        {target: values[source] for source, target in fields.items() if values[source] is not None}
    )
    try:
        return _ADAPTER.validate_python(payload)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(part) for part in error['loc'][1:]) or decision.action}: {error['msg']}"
            for error in exc.errors()
        )
        raise ActionError(f"{decision.action} was not valid: {problems}.") from None
