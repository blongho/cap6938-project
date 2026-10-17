# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Schemas of the knowledge-graph YAML source files in ``data/kg/``.

These live apart from ``models.py`` on purpose: codegen reads them to produce
``vocabulary.py``, which ``models.py`` imports, so they must load before the generated
module exists (ADR-009). They import nothing from the rest of the package.
"""

from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

KgId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9]+(?:_[a-z0-9]+)*$", max_length=64)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class _Source(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class AllergenDefinition(_Source):
    """One allergen class as declared in ``allergens.yaml``."""

    id: KgId
    label: Text
    reference: Text


class DietDefinition(_Source):
    """One diet as declared in ``diets.yaml``."""

    id: KgId
    label: Text
    description: Text
    reference: Text | None = None


def _require_unique(ids: list[str], kind: str) -> None:
    duplicates = sorted({item for item in ids if ids.count(item) > 1})
    if duplicates:
        raise ValueError(f"duplicate {kind} ids: {', '.join(duplicates)}")


class AllergenCatalog(_Source):
    """The whole allergens file. Ids must be unique so the generated Literal is a set."""

    allergens: tuple[AllergenDefinition, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique(self) -> Self:
        _require_unique([item.id for item in self.allergens], "allergen")
        return self


class DietCatalog(_Source):
    """The whole diets file. Ids must be unique so the generated Literal is a set."""

    diets: tuple[DietDefinition, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique(self) -> Self:
        _require_unique([item.id for item in self.diets], "diet")
        return self
