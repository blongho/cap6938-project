# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Unit weights come from a food's own portions, by name or by density, and are never guessed."""

from decimal import Decimal

import pytest

from nutricart.domain.models import FoodNutrients, FoodPortion, UnitWeight
from nutricart.nutrition.units import find_portion, starts_with, unit_weight
from tests.support import food

PIECE = ("medium", "whole", "fruit")


def weigh(unit: str, item: FoodNutrients, piece_words: tuple[str, ...] = PIECE) -> UnitWeight:
    weight = unit_weight(unit, item, piece_words=piece_words)
    assert weight is not None
    return weight


def test_a_measure_must_start_the_portion_name_as_a_whole_word() -> None:
    assert starts_with("cup, chopped", "cup")
    assert starts_with('Medium (3" dia)', "medium")
    assert not starts_with("cupcake", "cup")
    assert not starts_with("extra small", "small")


def test_the_same_measure_wins_over_density() -> None:
    oil = food(1, "Oil, olive", ("tbsp", "13.5"), ("cup", "216"))
    weight = weigh("tbsp", oil)
    assert weight.grams == Decimal("13.500")
    assert weight.source == "FDC 1: 1 tbsp = 13.5 g"


def test_other_volume_units_use_the_density_of_the_first_volume_portion() -> None:
    milk = food(2, "Milk, whole", ("cup", "244"))
    assert weigh("ml", milk).grams == Decimal("1.031")
    assert weigh("tsp", milk).grams == Decimal("5.083")
    assert weigh("pinch", milk).grams == Decimal("0.318")
    assert weigh("ml", milk).source.endswith("by volume")


def test_a_portion_of_half_a_cup_is_scaled_to_one_cup() -> None:
    rice = food(3, "Rice, white").model_copy(
        update={
            "portions": (
                FoodPortion(amount=Decimal("0.5"), unit="cup", gram_weight=Decimal("92.5")),
            )
        }
    )
    assert weigh("cup", rice).grams == Decimal("185.000")


def test_count_units_use_the_portion_named_by_their_word() -> None:
    chickpeas = food(4, "Chickpeas, canned", ("cup", "152"), ("can drained", "253"))
    garlic = food(5, "Garlic, raw", ("cup", "136"), ("clove", "3"))
    assert weigh("can", chickpeas).grams == Decimal("253.000")
    assert weigh("clove", garlic).grams == Decimal("3.000")


def test_a_piece_uses_the_configured_words_in_order() -> None:
    apple = food(6, "Apples, raw", ('large (3-1/4" dia)', "223"), ('medium (3" dia)', "182"))
    assert weigh("piece", apple).grams == Decimal("182.000")
    assert weigh("piece", apple, ("large",)).grams == Decimal("223.000")


@pytest.mark.parametrize("unit", ["piece", "can", "slice", "ml", "tbsp"])
def test_a_unit_no_portion_covers_has_no_weight(unit: str) -> None:
    assert unit_weight(unit, food(7, "Salmon, raw", ("oz", "28.35")), piece_words=PIECE) is None


def test_find_portion_prefers_the_earlier_word() -> None:
    portions = food(8, "x", ("whole", "100"), ("medium", "50")).portions
    found = find_portion(portions, ("medium", "whole"))
    assert found is not None
    assert found.unit == "medium"
