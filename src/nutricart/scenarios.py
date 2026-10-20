# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The demo's scripted scenarios, read from ``data/demo/scenarios.yaml``."""

from pathlib import Path
from typing import Final

from pydantic import ValidationError

from nutricart.benchmark import load_conversations, load_notes
from nutricart.domain.errors import ConfigError, validation_messages
from nutricart.domain.models import DemoScenario
from nutricart.yamlio import read_mapping

SCENARIOS_FILE: Final = Path("demo/scenarios.yaml")
_INVALID: Final = "The demo scenarios are invalid. Each entry in errors names a field."


def load_scenarios(data_dir: Path) -> tuple[DemoScenario, ...]:
    """Every scenario in order, each with its note's text filled in.

    Raises:
        ConfigError: The file is malformed, or names a note or conversation that does not
            exist, or a conversation about another note.
    """
    path = data_dir / SCENARIOS_FILE
    raw = read_mapping(path, shown=SCENARIOS_FILE.as_posix(), message=_INVALID)
    try:
        scenarios = tuple(DemoScenario.model_validate(item) for item in raw.get("scenarios", ()))
    except ValidationError as exc:
        raise ConfigError(_INVALID, errors=validation_messages(exc, whole="file")) from None
    notes = {note.id: note.note for note in load_notes(data_dir)}
    conversations = {item.id: item.note_id for item in load_conversations(data_dir)}
    errors: dict[str, list[str]] = {}
    resolved: list[DemoScenario] = []
    for scenario in scenarios:
        if scenario.note_id is not None and scenario.note_id not in notes:
            errors.setdefault(scenario.id, []).append("Names a note that does not exist.")
            continue
        if scenario.conversation is not None and (
            conversations.get(scenario.conversation) != scenario.note_id
        ):
            errors.setdefault(scenario.id, []).append(
                "Names a conversation that is not about the scenario's note."
            )
            continue
        note = notes[scenario.note_id] if scenario.note_id is not None else scenario.note
        resolved.append(scenario.model_copy(update={"note": note}))
    if errors:
        raise ConfigError(_INVALID, errors=errors)
    return tuple(resolved)
