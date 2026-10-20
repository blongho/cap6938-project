# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Each meal's share of the day's energy, for one client.

The configured shares split a day that has every meal. A meal the profile does not plan is
eaten elsewhere and keeps its share, unless the profile says the planned meals are all the
client eats; then the planned meals' shares are scaled up to the whole day.
"""

from decimal import Decimal

from nutricart.config import NutritionSettings
from nutricart.domain.models import ClientProfile, MealType


def energy_shares(profile: ClientProfile, nutrition: NutritionSettings) -> dict[MealType, Decimal]:
    """Every meal type's share of the profile's daily energy."""
    shares = {slot: Decimal(str(share)) for slot, share in nutrition.slot_energy_shares.items()}
    if not profile.meals_cover_day:
        return shares
    planned = sum((shares[slot] for slot, days in profile.meal_slots.items() if days), Decimal(0))
    return {slot: share / planned for slot, share in shares.items()}
