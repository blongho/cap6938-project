# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Grams in one recipe unit of one food, from the food's FoodData Central portions.

The rules, in order, for each unit a recipe uses:

* ``tsp``, ``tbsp`` and ``cup`` use the food's own portion of that measure when it has one.
* Every volume unit, including ``ml`` and ``pinch`` (a sixteenth of a teaspoon), otherwise
  uses the food's density, taken from its first volume portion.
* ``clove``, ``slice`` and ``can`` use the portion named by that word, such as "can drained".
* ``piece`` uses the first portion named by a configured word, such as "medium".

A unit no rule covers has no weight, and building the nutrient table fails until a reviewed
override supplies one. Nothing is guessed.
"""

import re
from collections.abc import Sequence
from decimal import Decimal
from typing import Final

from nutricart.domain.models import FoodNutrients, FoodPortion, UnitWeight

_MILLILITRES: Final[dict[str, Decimal]] = {
    "ml": Decimal(1),
    "tsp": Decimal("4.92892"),
    "tbsp": Decimal("14.7868"),
    "cup": Decimal("236.588"),
    "fl oz": Decimal("29.5735"),
}
_MILLILITRES["pinch"] = _MILLILITRES["tsp"] / 16
# Words a portion name may start with for each volume measure.
_VOLUME_WORDS: Final[dict[str, tuple[str, ...]]] = {
    "tbsp": ("tbsp", "tablespoon"),
    "tsp": ("tsp", "teaspoon"),
    "cup": ("cup",),
    "fl oz": ("fl oz", "fluid ounce"),
}
_COUNT_WORDS: Final[dict[str, tuple[str, ...]]] = {
    "clove": ("clove",),
    "slice": ("slice",),
    "can": ("can",),
}
_PRECISION: Final = Decimal("0.001")


def starts_with(label: str, word: str) -> bool:
    """Whether a portion name starts with ``word`` as a whole word."""
    return re.match(rf"{re.escape(word.lower())}(?![a-z])", label.strip().lower()) is not None


def grams_per_portion(portion: FoodPortion) -> Decimal:
    """Grams in one of the portion's measure; FoodData Central may describe, say, half a cup."""
    return portion.gram_weight / portion.amount


def find_portion(portions: Sequence[FoodPortion], words: Sequence[str]) -> FoodPortion | None:
    """The first portion, in FoodData Central's order, whose name starts with one of ``words``.

    Words are tried in the order given, so an earlier word wins over an earlier portion.
    """
    for word in words:
        for portion in portions:
            if starts_with(portion.unit, word):
                return portion
    return None


def unit_weight(unit: str, food: FoodNutrients, *, piece_words: Sequence[str]) -> UnitWeight | None:
    """Grams in one ``unit`` of ``food``, with the portion it came from, or ``None``."""
    portions = food.portions
    if unit in _VOLUME_WORDS and (own := find_portion(portions, _VOLUME_WORDS[unit])) is not None:
        return _from_portion(food, own, Decimal(1))
    if unit in _MILLILITRES:
        for measure, measure_words in _VOLUME_WORDS.items():
            if (portion := find_portion(portions, measure_words)) is not None:
                return _from_portion(food, portion, _MILLILITRES[unit] / _MILLILITRES[measure])
        return None
    words = _COUNT_WORDS.get(unit) or (tuple(piece_words) if unit == "piece" else ())
    if (portion := find_portion(portions, words)) is not None:
        return _from_portion(food, portion, Decimal(1))
    return None


def _from_portion(food: FoodNutrients, portion: FoodPortion, factor: Decimal) -> UnitWeight:
    measure = f"{portion.amount.normalize():f} {portion.unit}"
    source = f"FDC {food.fdc_id}: {measure} = {portion.gram_weight.normalize():f} g"
    if factor != 1:
        source = f"{source}, by volume"
    grams = (grams_per_portion(portion) * factor).quantize(_PRECISION)
    return UnitWeight(grams=grams, source=source[:200])
