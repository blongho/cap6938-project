# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Schema of the recipe source files in ``data/recipes/<source>/*.yaml``.

A source file states its provenance and license once, then lists recipes. An ingredient is
written as a short list, ``[quantity, unit, name]`` or ``[quantity, unit, name, note]``, so a
file reads like a recipe card and stays easy to review.
"""

from typing import Annotated, Final, Literal, Self

from pydantic import Field, StringConstraints, model_validator

from nutricart.domain.models import (
    FrozenModel,
    HttpsUrl,
    Label,
    MealType,
    Quantity,
    SpdxExpression,
)
from nutricart.domain.vocabulary import RecipeTag

# Units the shopping-list builder converts. A new unit is added here and there together.
Unit = Literal["g", "ml", "tsp", "tbsp", "cup", "piece", "clove", "can", "slice", "pinch"]
_LINE_FIELDS: Final = ("quantity", "unit", "name", "note")


class IngredientEntry(FrozenModel):
    """One ingredient line as authored."""

    quantity: Quantity
    unit: Unit
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)] | (
        None
    ) = None

    @model_validator(mode="before")
    @classmethod
    def _from_list(cls, value: object) -> object:
        if isinstance(value, list | tuple):
            if not 3 <= len(value) <= len(_LINE_FIELDS):
                raise ValueError("an ingredient is [quantity, unit, name] with an optional note")
            return dict(zip(_LINE_FIELDS, value, strict=False))
        return value

    @property
    def raw(self) -> str:
        """The line as a person would read it, such as "80 g rolled oats, toasted"."""
        quantity = f"{self.quantity.normalize():f}"
        text = f"{quantity} {self.unit} {self.name}"
        return f"{text}, {self.note}" if self.note else text


# An authored id separates words with hyphens only: an underscore marks a revision's variant
# of a recipe, such as "chicken-curry_no_onion", so a variant always names its base recipe.
AuthoredId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=48)]


class RecipeEntry(FrozenModel):
    """One recipe as authored."""

    id: AuthoredId
    title: Label
    meal_types: frozenset[MealType] = Field(min_length=1)
    servings: Annotated[int, Field(ge=1, le=12)]
    tags: frozenset[RecipeTag] = frozenset()
    ingredients: tuple[IngredientEntry, ...] = Field(min_length=2)
    steps_url: HttpsUrl | None = None


class RecipeSourceFile(FrozenModel):
    """One source file: where its recipes come from, under which license, and the recipes."""

    source: Label
    license: SpdxExpression
    recipes: tuple[RecipeEntry, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_ids(self) -> Self:
        ids = [recipe.id for recipe in self.recipes]
        duplicates = sorted({item for item in ids if ids.count(item) > 1})
        if duplicates:
            raise ValueError(f"duplicate recipe ids: {', '.join(duplicates)}")
        return self
