# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The question NutriCart asks when a note gives no daily calorie target (ADR-054).

A plan cannot be drafted without a target, and NutriCart never invents one. Instead of a bare
refusal, the dietitian gets a question with the published reference intakes for the client's
sex and age, read from the note's own words, and the floor below which a diet usually needs
medical supervision. The suggestion only informs the question; the dietitian's answer is the
target. Age and sex are read by pattern from the note rather than by the model, so the
question adds no model call and changes no recorded reply.
"""

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, model_validator

from nutricart.yamlio import read_mapping

Sex = Literal["male", "female"]

REFERENCE_INTAKES: Final = Path("nutrition/reference_intakes.yaml")
"""The table's location under the data directory."""

QUESTION: Final = "What daily calorie target should I plan for?"
NO_TARGET: Final = "The note gives no daily calorie target."
_ACTIVITY: Final = ("sedentary", "moderately active", "active")

_MALE: Final = r"man|male|gentleman|guy|boy|husband|father|dad"
_FEMALE: Final = r"woman|female|lady|girl|wife|mother|mom"
# "40 year old man", "40-year-old woman", "40 yo male", "man, 40", "man aged 40", "M 40", "40M".
_AGE_THEN_SEX: Final = re.compile(
    rf"\b(\d{{2,3}})\s*(?:-|\s)?\s*(?:years?|yrs?|y)?\s*(?:-|\s)?\s*(?:old|o)?\s*"
    rf"(?:-|\s)?\s*({_MALE}|{_FEMALE}|m|f)\b",
    re.IGNORECASE,
)
_SEX_THEN_AGE: Final = re.compile(
    rf"\b({_MALE}|{_FEMALE}|m|f)\s*,?\s*(?:aged|age)?\s*(\d{{2,3}})\b", re.IGNORECASE
)


class _Row(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    sex: Sex
    ages: tuple[int, int]
    kcal: tuple[int, int, int]

    @model_validator(mode="after")
    def _ordered(self) -> "_Row":
        if self.ages[0] > self.ages[1]:
            raise ValueError("ages must be [youngest, oldest]")
        if list(self.kcal) != sorted(self.kcal):
            raise ValueError("kcal must rise with activity")
        return self


class _Table(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    source: str
    source_short: str
    url: str
    rows: tuple[_Row, ...] = Field(min_length=1)


@dataclass(frozen=True)
class ReferenceIntakes:
    """Estimated daily calorie needs by sex and age, with the source to cite."""

    source_short: str
    rows: tuple[_Row, ...]

    def lookup(self, sex: Sex, age: int) -> tuple[int, int, int] | None:
        """Sedentary, moderately active and active kcal per day, or ``None`` outside the table."""
        for row in self.rows:
            if row.sex == sex and row.ages[0] <= age <= row.ages[1]:
                return row.kcal
        return None


def load_reference_intakes(path: Path) -> ReferenceIntakes:
    """Read and validate the reference table.

    Raises:
        ConfigError: The file is missing or is not a YAML mapping.
        pydantic.ValidationError: A row is malformed.
    """
    table = _Table.model_validate(
        read_mapping(path, shown=path.name, message="The reference intake table is invalid.")
    )
    return ReferenceIntakes(source_short=table.source_short, rows=table.rows)


def read_age_and_sex(text: str) -> tuple[int | None, Sex | None]:
    """The client's age and sex as a note states them, such as "40 year old man" or "F 29".

    Returns ``(None, None)`` when the note states neither in a form this recognises, and a
    sex alone when it names one without an age.
    """
    for pattern, age_group, sex_group in ((_AGE_THEN_SEX, 1, 2), (_SEX_THEN_AGE, 2, 1)):
        if match := pattern.search(text):
            return int(match.group(age_group)), _sex(match.group(sex_group))
    for word in re.findall(rf"\b({_MALE}|{_FEMALE})\b", text, re.IGNORECASE):
        return None, _sex(word)
    return None, None


def _sex(word: str) -> Sex:
    return "male" if re.fullmatch(_MALE + "|m", word, re.IGNORECASE) else "female"


def energy_guidance(
    text: str, reference: ReferenceIntakes, floors: dict[Sex, int]
) -> tuple[str, ...]:
    """What the dietitian sees under the question: the gap, the reference intakes, the floor.

    Each line fits a :data:`~nutricart.domain.models.Label`, so the result can be shown as
    a :class:`~nutricart.domain.models.PlanResult`'s details.
    """
    age, sex = read_age_and_sex(text)
    lines = [NO_TARGET]
    kcal = reference.lookup(sex, age) if sex is not None and age is not None else None
    if kcal is not None and sex is not None:
        who = f"a {'man' if sex == 'male' else 'woman'} aged {age}"
        levels = ", ".join(
            f"{value:,} ({level})" for value, level in zip(kcal, _ACTIVITY, strict=True)
        )
        lines.append(
            f"Reference intakes for {who} are {levels} kcal a day ({reference.source_short})."
        )
    for each in (sex,) if sex is not None else get_args(Sex):
        noun = "men" if each == "male" else "women"
        lines.append(
            f"Targets below {floors[each]:,} kcal a day for {noun} usually need medical "
            "supervision."
        )
    return tuple(lines)
