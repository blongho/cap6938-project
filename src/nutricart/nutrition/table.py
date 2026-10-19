# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The nutrient table: every ingredient the recipe library uses, linked to a food and weighed.

The table is built once from recorded FoodData Central responses and committed as
``data/nutrition/ingredients.jsonl``, so planning never waits on FoodData Central and
offline runs use exactly the numbers online runs do. Codegen rebuilds it from the committed
fixtures and a test fails when it drifts.

The build fails closed. An ingredient the linker cannot link, or a unit with no weight, stops
it with an error naming each gap. A gap is closed by a reviewed override in
``data/nutrition/overrides.yaml``, which records why the linker or the portion rule was
wrong. Overrides are counted, so the linker's quality stays visible.
"""

import json
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Annotated, Final, Literal, Self

from pydantic import Field, StringConstraints, ValidationError, model_validator

from nutricart.config import NutritionSettings
from nutricart.domain.errors import ConfigError, validation_messages
from nutricart.domain.kg_schema import KgId
from nutricart.domain.models import (
    FoodNutrients,
    FrozenModel,
    IngredientNutrition,
    Label,
    Quantity,
    Recipe,
    UnitWeight,
)
from nutricart.jsonl import read_jsonl
from nutricart.kg.loader import KnowledgeGraph, NodeKind
from nutricart.nutrition.linker import Linker, words
from nutricart.nutrition.units import find_portion, unit_weight
from nutricart.ports.nutrients import NutrientSource
from nutricart.recipes.source import Unit
from nutricart.yamlio import read_mapping

# Relative to the data directory.
NUTRITION_FILE: Final = Path("nutrition/ingredients.jsonl")
OVERRIDES_FILE: Final = Path("nutrition/overrides.yaml")
_INVALID: Final = "The nutrient table cannot be built. Each entry in errors names an ingredient."
_UNREADABLE: Final = "data/nutrition/overrides.yaml is invalid."
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=10, max_length=300)]


class LinkOverride(FrozenModel):
    """A reviewed food for an ingredient the linker got wrong or could not link."""

    kg_id: KgId
    fdc_id: Annotated[int, Field(gt=0)]
    reason: Reason


class PortionOverride(FrozenModel):
    """A reviewed weight for one unit of one ingredient.

    Either ``portion`` names one of the food's FoodData Central portions by its first words,
    such as "large" for eggs, or ``grams`` and ``source`` give a cited weight.
    """

    kg_id: KgId
    unit: Unit
    portion: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)] | None = None
    grams: Quantity | None = None
    source: Label | None = None
    reason: Reason

    @model_validator(mode="after")
    def _one_way(self) -> Self:
        cited = self.grams is not None and self.source is not None
        if (self.portion is not None) == cited or (self.grams is None) != (self.source is None):
            raise ValueError("give either portion, or grams with source")
        return self


class Overrides(FrozenModel):
    """The whole overrides file."""

    links: tuple[LinkOverride, ...] = ()
    portions: tuple[PortionOverride, ...] = ()

    @model_validator(mode="after")
    def _unique(self) -> Self:
        links = [item.kg_id for item in self.links]
        portions = [(item.kg_id, item.unit) for item in self.portions]
        if len(set(links)) != len(links) or len(set(portions)) != len(portions):
            raise ValueError("each ingredient, and each ingredient and unit, may appear once")
        return self


def load_overrides(path: Path) -> Overrides:
    """Read the overrides file; a missing file means no overrides."""
    if not path.is_file():
        return Overrides()
    try:
        return Overrides.model_validate(read_mapping(path, shown=path.name, message=_UNREADABLE))
    except ValidationError as exc:
        raise ConfigError(_UNREADABLE, errors=validation_messages(exc, whole="file")) from None


def units_by_ingredient(recipes: Iterable[Recipe]) -> dict[str, frozenset[str]]:
    """Each ingredient the recipes use, with the units they measure it in, grams aside."""
    found: dict[str, set[str]] = {}
    for recipe in recipes:
        for line in recipe.ingredients:
            if line.kg_id is None:
                continue
            units = found.setdefault(line.kg_id, set())
            if line.unit != "g":
                units.add(line.unit)
    return {kg_id: frozenset(units) for kg_id, units in found.items()}


def build_nutrition_table(
    kg: KnowledgeGraph,
    recipes: Iterable[Recipe],
    source: NutrientSource,
    settings: NutritionSettings,
    overrides: Overrides,
    *,
    progress: Callable[[str, str], None] | None = None,
) -> tuple[IngredientNutrition, ...]:
    """Link and weigh every ingredient the recipes use, sorted by ingredient id.

    ``progress`` is called with each ingredient id and its outcome, for long recordings.

    Raises:
        ConfigError: An ingredient could not be linked to a food with complete nutrients, a
            unit has no weight, or an override names an unknown ingredient or portion.
        ExternalServiceError: FoodData Central failed, or offline replay lacks a response.
    """
    linker = Linker(
        source,
        data_types=settings.data_types,
        search_limit=settings.search_limit,
        min_score=settings.min_link_score,
    )
    links = {item.kg_id: item for item in overrides.links}
    portion_overrides: dict[tuple[str, str], PortionOverride] = {
        (item.kg_id, item.unit): item for item in overrides.portions
    }
    errors: dict[str, list[str]] = {}
    used = units_by_ingredient(recipes)
    for kg_id in sorted(set(links) | {key[0] for key in portion_overrides}):
        if kg_id not in used:
            errors.setdefault(kg_id, []).append("An override names an ingredient no recipe uses.")
    rows: list[IngredientNutrition] = []
    for kg_id in sorted(used):
        label = kg.label(NodeKind.INGREDIENT, kg_id)
        piece_words = (*settings.piece_portions, *words(label))

        def weigh(
            food: FoodNutrients, kg_id: str = kg_id, piece_words: tuple[str, ...] = piece_words
        ) -> dict[str, UnitWeight | str]:
            return {
                unit: _weigh(food, unit, piece_words, portion_overrides.get((kg_id, unit)))
                for unit in sorted(used[kg_id])
            }

        linked = _link(kg, kg_id, used[kg_id], linker, source, links.get(kg_id), weigh, settings)
        if isinstance(linked, str):
            errors.setdefault(kg_id, []).append(linked)
            if progress is not None:
                progress(kg_id, "unlinked")
            continue
        food, linked_by, link_score = linked
        weights: dict[str, UnitWeight] = {}
        for unit, weight in weigh(food).items():
            if isinstance(weight, str):
                errors.setdefault(kg_id, []).append(weight)
            else:
                weights[unit] = weight
        if progress is not None:
            progress(kg_id, f"{linked_by}: {food.description}")
        if food.per_100g is None:  # pragma: no cover - _link only returns complete foods
            continue
        rows.append(
            IngredientNutrition(
                kg_id=kg_id,
                fdc_id=food.fdc_id,
                description=food.description,
                data_type=food.data_type,
                linked_by=linked_by,
                link_score=link_score,
                per_100g=food.per_100g,
                unit_weights=weights,
            )
        )
    if errors:
        raise ConfigError(_INVALID, errors=errors)
    return tuple(rows)


def _link(
    kg: KnowledgeGraph,
    kg_id: str,
    units: frozenset[str],
    linker: Linker,
    source: NutrientSource,
    override: LinkOverride | None,
    weigh: Callable[[FoodNutrients], dict[str, UnitWeight | str]],
    settings: NutritionSettings,
) -> tuple[FoodNutrients, Literal["linker", "override"], float | None] | str:
    """The override's food, or the best candidate with complete nutrients.

    Up to ``settings.candidates_tried`` complete candidates are fetched, and the first that
    weighs every unit the recipes use wins. When none does, the first complete one is kept
    and its missing weights are reported as gaps.
    """
    if override is not None:
        food = source.nutrients(override.fdc_id)
        if food.per_100g is None:
            return f"Override food {override.fdc_id} lacks energy or a macronutrient."
        return food, "override", None
    names = (kg.label(NodeKind.INGREDIENT, kg_id), *kg.aliases.get(kg_id, ()))
    canned = "can" in units
    first: tuple[FoodNutrients, float] | None = None
    tried = 0
    for scored in linker.candidates(names, canned=canned):
        if tried == settings.candidates_tried:
            break
        food = source.nutrients(scored.candidate.fdc_id)
        if food.per_100g is None:
            continue
        tried += 1
        if first is None:
            first = (food, scored.score)
        if all(isinstance(weight, UnitWeight) for weight in weigh(food).values()):
            return food, "linker", round(scored.score, 4)
    if first is not None:
        return first[0], "linker", round(first[1], 4)
    return "No FoodData Central food matched well enough. Add a link override."


def _weigh(
    food: FoodNutrients,
    unit: str,
    piece_words: tuple[str, ...],
    override: PortionOverride | None,
) -> UnitWeight | str:
    if override is not None:
        if override.grams is not None and override.source is not None:
            return UnitWeight(grams=override.grams, source=override.source)
        named = (override.portion or "",)
        if find_portion(food.portions, named) is None:
            return f"Food {food.fdc_id} has no portion named '{override.portion}'."
        weight = unit_weight("piece", food, piece_words=named)
        return weight if weight is not None else f"Food {food.fdc_id} has no usable portion."
    weight = unit_weight(unit, food, piece_words=piece_words)
    if weight is None:
        return (
            f"No portion of food {food.fdc_id} gives the weight of one {unit}. "
            "Add a portion override."
        )
    return weight


def render_nutrition_table(rows: Iterable[IngredientNutrition]) -> str:
    """The committed table: one ingredient per line, keys sorted so the file is stable."""
    return "".join(
        json.dumps(
            row.model_dump(mode="json"), ensure_ascii=False, separators=(",", ":"), sort_keys=True
        )
        + "\n"
        for row in rows
    )


def load_nutrition_table(path: Path) -> Mapping[str, IngredientNutrition]:
    """Read the committed table, keyed by ingredient id."""
    return {row.kg_id: row for row in read_jsonl(path, IngredientNutrition)}
