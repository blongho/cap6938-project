# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""A note's age and sex point to the published reference intakes quoted in the question."""

import pytest

from nutricart.domain.models import PlanResult
from nutricart.nutrition.reference_intake import (
    REFERENCE_INTAKES,
    Sex,
    energy_guidance,
    load_reference_intakes,
    read_age_and_sex,
)
from tests.conftest import PROJECT_ROOT

REFERENCE = load_reference_intakes(PROJECT_ROOT / "data" / REFERENCE_INTAKES)
FLOORS: dict[Sex, int] = {"male": 1500, "female": 1200}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("40 year old man. Eats once a day.", (40, "male")),
        ("A 40-year-old woman who runs.", (40, "female")),
        ("35 yo male, desk job", (35, "male")),
        ("F 29, training for a half marathon.", (29, "female")),
        ("Vegan, M 30, 2,800 kcal/day.", (30, "male")),
        ("Client: woman, 62, lives alone.", (62, "female")),
        ("Man aged 70.", (70, "male")),
        ("Retired gentleman who cooks for one.", (None, "male")),
        ("Family of four, 1,800 kcal, no spinach.", (None, None)),
        ("Dinners take 40 min to cook.", (None, None)),
    ],
)
def test_age_and_sex_are_read_as_notes_state_them(
    text: str, expected: tuple[int | None, str | None]
) -> None:
    assert read_age_and_sex(text) == expected


def test_the_table_covers_every_adult_age_for_both_sexes() -> None:
    sexes: tuple[Sex, ...] = ("male", "female")
    for sex in sexes:
        for age in range(19, 121):
            assert REFERENCE.lookup(sex, age) is not None, (sex, age)
    assert REFERENCE.lookup("male", 17) is None


def test_a_minor_gets_no_adult_reference_only_the_floor() -> None:
    gap, floor = energy_guidance("A 16 year old boy.", REFERENCE, FLOORS)
    assert gap == "The note gives no daily calorie target."
    assert "1,500" in floor


def test_every_line_fits_a_plan_result_detail() -> None:
    for text in ("40 year old man", "F 29", "woman, 80", "no facts"):
        guidance = energy_guidance(text, REFERENCE, FLOORS)
        PlanResult(
            status="needs_clarification",
            trace_id="0" * 32,
            clarification="What daily calorie target should I plan for?",
            details=guidance,
        )


def test_the_docker_image_carries_the_table() -> None:
    # The runtime image copies only the data files it names, and the parser loads this table
    # at startup, so an image without it cannot plan.
    dockerfile = (PROJECT_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert str(REFERENCE_INTAKES) in dockerfile
