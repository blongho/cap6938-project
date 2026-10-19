# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""How a shopper buys each ingredient, and rounding a week's total up to a buyable amount.

The units the recipes use decide how an ingredient is bought:

* only spoon measures (``tsp``, ``tbsp``, ``pinch``): by the spoon, as a recipe asks, up to
  a configured number of tablespoons, and by the fluid ounce above it;
* a liquid in ``ml``, perhaps with spoon measures: by the fluid ounce;
* one count unit (``piece``, ``clove``, ``can``, ``slice``), perhaps with weighed lines: by
  that count, so tuna in grams and in cans becomes a number of cans;
* anything else, such as grams with cups or two count units: by weight, in ounces under a
  pound and in pounds from there.

Totals always round up, because a list that falls short is worse than a little left over.
"""

from collections.abc import Collection
from decimal import ROUND_CEILING, ROUND_HALF_EVEN, Decimal
from typing import Final, Literal

from nutricart.config import ShoppingSettings
from nutricart.nutrition.units import MILLILITRES

Kind = Literal["spoon", "liquid", "count", "weight"]

GRAMS_PER_OUNCE: Final = Decimal("28.349523125")
OUNCES_PER_POUND: Final = Decimal(16)
COUNT_UNITS: Final = frozenset({"piece", "clove", "can", "slice"})
SPOON_UNITS: Final = frozenset({"tsp", "tbsp", "pinch"})
LIQUID_UNIT: Final = "ml"
# Sums of divided quantities can land a hair above a whole number, such as 2.0000000001
# cans; they are settled to this precision before rounding up.
_SETTLE: Final = Decimal("0.001")
_TEASPOONS_PER_TABLESPOON: Final = Decimal(3)


def kind_of(units: Collection[str]) -> Kind:
    """How an ingredient measured in ``units`` across the week's recipes is bought."""
    unit_set = frozenset(units)
    if unit_set <= SPOON_UNITS:
        return "spoon"
    if LIQUID_UNIT in unit_set and unit_set <= SPOON_UNITS | {LIQUID_UNIT}:
        return "liquid"
    if len(unit_set & COUNT_UNITS) == 1:
        return "count"
    return "weight"


def round_up(value: Decimal, step: Decimal) -> Decimal:
    """``value`` rounded up to a multiple of ``step``."""
    return (_settle(value) / step).to_integral_value(rounding=ROUND_CEILING) * step


def by_spoon(millilitres: Decimal, settings: ShoppingSettings) -> tuple[Decimal, str]:
    """Teaspoons under a tablespoon, tablespoons up to the limit, fluid ounces above it."""
    teaspoons = _settle(millilitres / MILLILITRES["tsp"])
    if teaspoons < _TEASPOONS_PER_TABLESPOON:
        return round_up(teaspoons, _step(settings.teaspoon_step)), "tsp"
    tablespoons = _settle(millilitres / MILLILITRES["tbsp"])
    if tablespoons > _step(settings.spoon_limit_tbsp):
        return by_fluid_ounce(millilitres, settings)
    return round_up(tablespoons, _step(settings.tablespoon_step)), "tbsp"


def by_fluid_ounce(millilitres: Decimal, settings: ShoppingSettings) -> tuple[Decimal, str]:
    """Fluid ounces, as liquids are labelled in U.S. stores."""
    return round_up(millilitres / MILLILITRES["fl oz"], _step(settings.fluid_ounce_step)), "fl oz"


def by_count(count: Decimal, unit: str) -> tuple[Decimal, str]:
    """Whole units: nobody buys half a can."""
    return round_up(count, Decimal(1)), unit


def by_weight(grams: Decimal, settings: ShoppingSettings) -> tuple[Decimal, str]:
    """Ounces under a pound, pounds from there, so 340 g becomes 12 oz."""
    ounces = round_up(grams / GRAMS_PER_OUNCE, _step(settings.ounce_step))
    if ounces < OUNCES_PER_POUND:
        return ounces, "oz"
    return round_up(grams / GRAMS_PER_OUNCE / OUNCES_PER_POUND, _step(settings.pound_step)), "lb"


def format_quantity(quantity: Decimal) -> str:
    """A quantity as people write it: ``12`` and ``1.5``, never ``12.00`` or ``1.2E+1``."""
    return f"{quantity.normalize():f}"


def _settle(value: Decimal) -> Decimal:
    return value.quantize(_SETTLE, rounding=ROUND_HALF_EVEN)


def _step(value: float) -> Decimal:
    return Decimal(str(value))
