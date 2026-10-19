# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""JSON Schema for strict structured output, derived from a Pydantic model.

Strict decoding needs closed objects in which every property is required, and providers
accept only part of JSON Schema. The model's own schema is reduced to that subset here, and
the reply is still validated by the full model, so bounds dropped from the schema are
enforced after decoding.
"""

from typing import Final

from pydantic import BaseModel, JsonValue

# Annotation and bound keywords that strict decoders reject or ignore. Pydantic validation of
# the reply enforces the bounds instead.
_DROPPED: Final = frozenset(
    {
        "default",
        "title",
        "minLength",
        "maxLength",
        "pattern",
        "format",
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "minItems",
        "maxItems",
        "uniqueItems",
    }
)


def strict_json_schema(model: type[BaseModel]) -> dict[str, JsonValue]:
    """Return ``model``'s schema in the strict structured-output subset.

    The top-level ``title`` is kept, because providers use it to name the schema.
    """
    schema = model.model_json_schema()
    reduced = _reduce(schema)
    if not isinstance(reduced, dict):
        raise TypeError(f"{model.__name__} does not produce an object schema")
    reduced["title"] = schema["title"]
    return reduced


def _reduce(node: JsonValue) -> JsonValue:
    if isinstance(node, list):
        return [_reduce(item) for item in node]
    if not isinstance(node, dict):
        return node
    reduced = {key: _reduce(value) for key, value in node.items() if key not in _DROPPED}
    if isinstance(properties := node.get("properties"), dict):
        # A model's docstring is written for developers, so only field descriptions, which are
        # written for the language model, survive. Property names are data, not keywords, so
        # they are copied rather than filtered.
        reduced.pop("description", None)
        reduced["properties"] = {name: _reduce(value) for name, value in properties.items()}
        reduced["required"] = list(properties)
        reduced["additionalProperties"] = False
    if isinstance(definitions := node.get("$defs"), dict):
        reduced["$defs"] = {name: _reduce(value) for name, value in definitions.items()}
    return reduced
