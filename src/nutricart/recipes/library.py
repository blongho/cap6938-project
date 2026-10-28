# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Builds the normalized recipe file from the authored sources, and reads it back.

Building fails closed. Every ingredient must resolve to a knowledge-graph node, so no recipe
can enter the library with an ingredient the safety checker cannot reason about. Every
source must carry a license on the allowlist, so nothing non-redistributable is committed.
"""

import json
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Final

from pydantic import ValidationError

from nutricart.domain.errors import ConfigError, validation_messages
from nutricart.domain.models import IngredientLine, LibraryName, Recipe
from nutricart.jsonl import read_jsonl
from nutricart.kg.loader import KnowledgeGraph
from nutricart.recipes.source import RecipeSourceFile
from nutricart.yamlio import read_mapping

# Relative to the data directory.
RECIPES_FILE: Final = Path("recipes/recipes.jsonl")
ARCHIVE_RECIPES_FILE: Final = Path("recipes/archive/recipes.jsonl")
# Each library's recipes, relative to the data directory, and its index, relative to the
# index directory. The project library's index is the index directory itself.
LIBRARY_RECIPES: Final[Mapping[LibraryName, Path]] = {
    "project": RECIPES_FILE,
    "archive": ARCHIVE_RECIPES_FILE,
}
LIBRARY_INDEX: Final[Mapping[LibraryName, Path]] = {
    "project": Path(),
    "archive": Path("archive"),
}
# Licenses that allow committing and redistributing a recipe with attribution at most.
ALLOWED_LICENSES: Final = frozenset({"CC-BY-4.0", "CC0-1.0", "Unlicense"})
_INVALID: Final = "A recipe source is invalid. Each entry in errors names a file and recipe."


def source_files(recipes_dir: Path) -> tuple[Path, ...]:
    """Every authored source file, in a stable order; the imported archive is not one."""
    return tuple(sorted(recipes_dir.glob("project/*.yaml")))


def build_recipes(recipes_dir: Path, kg: KnowledgeGraph) -> tuple[Recipe, ...]:
    """Validate every source file and normalize its recipes, sorted by id.

    Raises:
        ConfigError: A file is malformed, a license is not allowed, an id repeats across
            files, or an ingredient is not in the knowledge graph. Errors name the file,
            recipe and ingredient.
    """
    errors: dict[str, list[str]] = {}
    recipes: dict[str, Recipe] = {}
    for path in source_files(recipes_dir):
        shown = path.relative_to(recipes_dir).as_posix()
        try:
            source = RecipeSourceFile.model_validate(
                read_mapping(path, shown=shown, message=_INVALID)
            )
        except ValidationError as exc:
            errors.update(validation_messages(exc, prefix=f"{shown}: ", whole="file"))
            continue
        if source.license not in ALLOWED_LICENSES:
            errors.setdefault(shown, []).append(
                f"License {source.license} is not on the allowlist."
            )
            continue
        for entry in source.recipes:
            where = f"{shown}: {entry.id}"
            if entry.id in recipes:
                errors.setdefault(where, []).append("This id is already used by another file.")
                continue
            lines: list[IngredientLine] = []
            for item in entry.ingredients:
                kg_id = kg.resolve(item.name)
                if kg_id is None:
                    errors.setdefault(where, []).append(
                        f"'{item.name}' is not in the knowledge graph."
                    )
                    continue
                lines.append(
                    IngredientLine(
                        raw=item.raw,
                        name=item.name,
                        quantity=item.quantity,
                        unit=item.unit,
                        kg_id=kg_id,
                    )
                )
            if len(lines) == len(entry.ingredients):
                recipes[entry.id] = Recipe(
                    id=entry.id,
                    title=entry.title,
                    meal_types=entry.meal_types,
                    servings=entry.servings,
                    ingredients=tuple(lines),
                    tags=entry.tags,
                    steps_url=entry.steps_url,
                    source=source.source,
                    license=source.license,
                )
    if errors:
        raise ConfigError(_INVALID, errors=errors)
    return tuple(recipes[key] for key in sorted(recipes))


def render_recipes(recipes: Iterable[Recipe]) -> str:
    """The normalized file: one recipe per line.

    Sets are written sorted, because a frozenset serializes in hash order, which varies
    between runs. Sorting keeps the file byte-identical, so the drift test is meaningful.
    """
    lines = []
    for recipe in recipes:
        row = recipe.model_dump(mode="json")
        row["meal_types"] = sorted(row["meal_types"])
        row["tags"] = sorted(row["tags"])
        if row.get("provenance") is None:
            row.pop("provenance", None)
        lines.append(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
    return "".join(lines)


def load_recipes(path: Path) -> tuple[Recipe, ...]:
    """Read the normalized recipe file."""
    return read_jsonl(path, Recipe)
