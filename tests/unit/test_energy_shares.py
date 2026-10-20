# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Meals eaten elsewhere keep their share of the day; meals that are all the client eats share
all of it."""

from decimal import Decimal

import pytest

from nutricart.config import Settings
from nutricart.domain.models import ClientProfile, MealType
from nutricart.nutrition.shares import energy_shares


def profile(slots: dict[MealType, int], *, cover: bool) -> ClientProfile:
    return ClientProfile(
        servings=1, kcal_per_day=1000, diet="omnivore", meal_slots=slots, meals_cover_day=cover
    )


def test_meals_eaten_elsewhere_keep_the_configured_shares(settings: Settings) -> None:
    shares = energy_shares(profile({"dinner": 7}, cover=False), settings.nutrition)
    assert shares["dinner"] == Decimal(str(settings.nutrition.slot_energy_shares["dinner"]))


@pytest.mark.parametrize(
    "slots", [{"dinner": 7}, {"lunch": 7, "dinner": 7}, {"breakfast": 7, "lunch": 7, "dinner": 7}]
)
def test_meals_that_are_all_the_client_eats_share_the_whole_day(
    settings: Settings, slots: dict[MealType, int]
) -> None:
    shares = energy_shares(profile(slots, cover=True), settings.nutrition)
    assert sum(shares[slot] for slot in slots) == Decimal(1)
