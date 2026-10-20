# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Prompts are versioned by hash, and the LLM schema is the strict subset of the model's."""

from typing import Any

import pytest
from jinja2 import UndefinedError

from nutricart.domain.llm_schema import strict_json_schema
from nutricart.domain.models import IntakeExtraction
from nutricart.prompts import combined_hash, load_prompt

INTAKE_PROMPTS = ("intake_system.j2", "intake_note.j2", "intake_reprompt.j2")


def objects(node: Any) -> list[dict[str, Any]]:
    if isinstance(node, list):
        return [found for item in node for found in objects(item)]
    if not isinstance(node, dict):
        return []
    own = [node] if "properties" in node else []
    return own + [found for value in node.values() for found in objects(value)]


@pytest.mark.parametrize("name", INTAKE_PROMPTS)
def test_license_headers_never_reach_the_model(name: str) -> None:
    prompt = load_prompt(name)
    rendered = prompt.render(diets=["Vegan"], note="n", answers=[], problems=["p"])
    assert "SPDX" not in rendered
    assert len(prompt.sha256) == 64


def test_a_missing_variable_fails_instead_of_rendering_blank() -> None:
    with pytest.raises(UndefinedError):
        load_prompt("intake_note.j2").render()


def test_template_syntax_in_a_note_is_not_evaluated() -> None:
    rendered = load_prompt("intake_note.j2").render(
        note="{{ 7 * 7 }} {% raw %}", answers=[{"question": "Which?", "answer": "{{ 6 * 6 }}"}]
    )
    assert "{{ 7 * 7 }} {% raw %}" in rendered
    assert "The dietitian answered: {{ 6 * 6 }}" in rendered


def test_the_combined_hash_changes_with_any_template() -> None:
    prompts = [load_prompt(name) for name in INTAKE_PROMPTS]
    assert combined_hash(*prompts) == combined_hash(*prompts)
    assert combined_hash(*prompts) != combined_hash(*prompts[:2])


def test_every_object_is_closed_with_every_property_required() -> None:
    schema = strict_json_schema(IntakeExtraction)
    found = objects(schema)
    assert len(found) == 3
    for node in found:
        assert node["additionalProperties"] is False
        assert node["required"] == list(node["properties"])
        assert "description" not in node


def test_unsupported_keywords_are_dropped_but_field_guidance_is_kept() -> None:
    schema = strict_json_schema(IntakeExtraction)
    text = str(schema)
    for keyword in ("'default'", "'minLength'", "'maxLength'", "'maximum'"):
        assert keyword not in text
    assert schema["title"] == "IntakeExtraction"
    properties = schema["properties"]
    assert isinstance(properties, dict)
    allergies = properties["allergies"]
    assert isinstance(allergies, dict)
    assert "description" in allergies
