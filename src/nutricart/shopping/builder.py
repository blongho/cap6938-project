# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""From a verified week to one shopping list.

Each planned meal contributes its recipe's lines times ``scale * servings / recipe servings``:
the scale is one person's portion and the household eats ``servings`` of them. Lines are
merged by knowledge-graph ingredient, so "whole milk" and "milk" become one item, named for
what a shopper looks for: the graph's buy-as name, else its label. Each item is then put in
the unit a shopper buys it by and rounded up (:mod:`nutricart.shopping.units`). Where an
ingredient's lines use units of different kinds, they are converted through the committed
nutrient table's gram weights, the same weights the verifier used, so the list and the
nutrition check agree on every quantity.

Pantry staples, such as salt, spices and oil, stay on the list but come last, marked to check
before buying: the week needs a teaspoon, and the jar a kitchen already has usually covers it.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Final

from nutricart.config import ShoppingSettings
from nutricart.domain.models import (
    IngredientLine,
    IngredientNutrition,
    MealPlan,
    PlannedMeal,
    Recipe,
    ShoppingItem,
    ShoppingList,
)
from nutricart.nutrition.units import MILLILITRES
from nutricart.nutrition.verifier import line_grams
from nutricart.shopping.units import (
    COUNT_UNITS,
    by_count,
    by_fluid_ounce,
    by_spoon,
    by_weight,
    kind_of,
)

# The precision of an item's grams; a list scorer allows half of it as rounding.
GRAM_STEP: Final = Decimal("0.1")


@dataclass
class _Need:
    """Everything the week asks of one ingredient."""

    name: str
    kg_id: str | None
    lines: list[tuple[IngredientLine, Decimal]] = field(default_factory=list)
    recipe_ids: dict[str, None] = field(default_factory=dict)


def meal_amounts(
    meal: PlannedMeal, recipe: Recipe, servings: int
) -> tuple[tuple[IngredientLine, Decimal], ...]:
    """Each line of a planned meal's recipe with the amount the household eats at that meal.

    One person's portion is ``meal.scale`` of a recipe serving, and the household eats
    ``servings`` of them, so each line is scaled by ``scale * servings / recipe servings``.
    """
    factor = meal.scale * servings / recipe.servings
    return tuple((line, line.quantity * factor) for line in recipe.ingredients)


def build_shopping_list(
    plan: MealPlan,
    *,
    servings: int,
    recipes: Mapping[str, Recipe],
    table: Mapping[str, IngredientNutrition],
    name_of: Callable[[str], str],
    settings: ShoppingSettings,
) -> ShoppingList:
    """Merge, scale and round the week's ingredients, sorted by name with the pantry last.

    Args:
        plan: The verified week.
        servings: People each meal feeds.
        recipes: Every recipe, by id.
        table: The nutrient table, for gram weights when units must be converted.
        name_of: The display name of a knowledge-graph ingredient.
        settings: Rounding steps, ingredients never bought and pantry staples.

    Raises:
        ConfigError: A line needs a gram weight the nutrient table lacks.
    """
    needs: dict[str, _Need] = {}
    for meal in plan.slots:
        recipe = recipes[meal.recipe_id]
        for line, amount in meal_amounts(meal, recipe, servings):
            if line.kg_id in settings.not_bought:
                continue
            key = line.kg_id or f"name:{line.name}"
            need = needs.get(key)
            if need is None:
                name = name_of(line.kg_id) if line.kg_id else line.name
                need = needs[key] = _Need(name=name, kg_id=line.kg_id)
            need.lines.append((line, amount))
            need.recipe_ids[recipe.id] = None
    items = [_item(need, table, settings) for need in needs.values()]
    return ShoppingList(
        items=tuple(sorted(items, key=lambda item: (item.pantry, item.name, item.unit)))
    )


def _item(
    need: _Need, table: Mapping[str, IngredientNutrition], settings: ShoppingSettings
) -> ShoppingItem:
    units = {line.unit for line, _ in need.lines}
    grams = sum((amount * _grams_each(line, table) for line, amount in need.lines), Decimal(0))
    kind = kind_of(units)
    if kind == "spoon":
        quantity, unit = by_spoon(_millilitres(need), settings)
    elif kind == "liquid":
        quantity, unit = by_fluid_ounce(_millilitres(need), settings)
    elif kind == "count":
        (unit,) = units & COUNT_UNITS
        each = _grams_each(next(line for line, _ in need.lines if line.unit == unit), table)
        count = sum(
            (
                amount if line.unit == unit else amount * _grams_each(line, table) / each
                for line, amount in need.lines
            ),
            Decimal(0),
        )
        quantity, unit = by_count(count, unit)
    else:
        quantity, unit = by_weight(grams, settings)
    return ShoppingItem(
        name=need.name,
        quantity=quantity,
        unit=unit,
        kg_id=need.kg_id,
        grams=grams.quantize(GRAM_STEP, rounding=ROUND_HALF_EVEN),
        recipe_ids=tuple(need.recipe_ids),
        pantry=need.kg_id in settings.pantry,
    )


def _millilitres(need: _Need) -> Decimal:
    return sum((amount * MILLILITRES[line.unit] for line, amount in need.lines), Decimal(0))


def _grams_each(line: IngredientLine, table: Mapping[str, IngredientNutrition]) -> Decimal:
    """Grams in one of the line's units."""
    return line_grams(line, table) / line.quantity
