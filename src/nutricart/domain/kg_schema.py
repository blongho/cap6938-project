# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Schemas of the knowledge-graph YAML source files in ``data/kg/``.

These live apart from ``models.py`` on purpose: codegen reads them to produce
``vocabulary.py``, which ``models.py`` imports, so they must load before the generated
module exists. They import nothing from the rest of the package.

The schemas check each file on its own. Rules that span files, such as an ingredient naming
an allergen that exists, are checked when the graph is assembled in ``nutricart.kg.loader``.
"""

from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

KgId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9]+(?:_[a-z0-9]+)*$", max_length=64)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Citation = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
Alias = Annotated[
    str, StringConstraints(strip_whitespace=True, to_lower=True, min_length=1, max_length=80)
]


class _Source(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class AllergenDefinition(_Source):
    """One allergen class as declared in ``allergens.yaml``."""

    id: KgId
    label: Text
    reference: Text


class AmbiguousTerm(_Source):
    """A word that names several allergen classes at once, such as "nuts".

    The parser excludes every class the word can mean and asks which one the note meant, so
    the ambiguity can only make a plan stricter until the dietitian answers.
    """

    term: Alias
    aliases: tuple[Alias, ...] = ()
    means: tuple[KgId, ...] = Field(min_length=2)


class DietDefinition(_Source):
    """One diet as declared in ``diets.yaml``.

    ``includes`` names diets whose rules this one also follows, so a vegan diet inherits
    every vegetarian violation without repeating it. ``aliases`` are other words a note may
    use for the diet, such as "plant-based".
    """

    id: KgId
    label: Text
    description: Text
    reference: Text | None = None
    includes: tuple[KgId, ...] = ()
    aliases: tuple[Alias, ...] = ()


class IngredientDefinition(_Source):
    """One ingredient node as declared in ``ingredients.yaml``.

    Allergens and diet violations are declared only at the root of a family, such as milk.
    Everything that ``is_a`` the root or is ``derived_from`` it inherits them, so a new cheese
    needs no allergen line of its own.

    ``buy_as`` names the form to buy when stores sell the food in several forms and the
    recipes use one, such as ground cinnamon rather than cinnamon sticks.
    """

    id: KgId
    label: Text
    aliases: tuple[Alias, ...] = ()
    buy_as: Text | None = None
    is_a: tuple[KgId, ...] = ()
    derived_from: tuple[KgId, ...] = ()
    contains_allergen: tuple[KgId, ...] = ()
    violates_diet: tuple[KgId, ...] = ()
    refs: tuple[KgId, ...] = ()

    @model_validator(mode="after")
    def _relations_are_cited(self) -> Self:
        related = (*self.is_a, *self.derived_from)
        if self.id in related:
            raise ValueError(f"{self.id} cannot be related to itself")
        if (related or self.contains_allergen or self.violates_diet) and not self.refs:
            raise ValueError(f"{self.id} declares relations, so it must cite at least one ref")
        if self.buy_as is not None and self.buy_as.casefold() == self.label.casefold():
            raise ValueError(f"{self.id} buy_as repeats the label; leave it out")
        return self


def _require_unique(ids: list[str], kind: str) -> None:
    duplicates = sorted({item for item in ids if ids.count(item) > 1})
    if duplicates:
        raise ValueError(f"duplicate {kind} ids: {', '.join(duplicates)}")


class AllergenCatalog(_Source):
    """The whole allergens file. Ids must be unique so the generated Literal is a set."""

    allergens: tuple[AllergenDefinition, ...] = Field(min_length=1)
    ambiguous_terms: tuple[AmbiguousTerm, ...] = ()

    @model_validator(mode="after")
    def _unique(self) -> Self:
        _require_unique([item.id for item in self.allergens], "allergen")
        _require_unique([item.term for item in self.ambiguous_terms], "ambiguous term")
        known = {item.id for item in self.allergens}
        unknown = sorted(
            f"{item.term} means {target}"
            for item in self.ambiguous_terms
            for target in item.means
            if target not in known
        )
        if unknown:
            raise ValueError(f"ambiguous terms name unknown allergens: {'; '.join(unknown)}")
        return self


class DietCatalog(_Source):
    """The whole diets file. Ids must be unique so the generated Literal is a set."""

    diets: tuple[DietDefinition, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique(self) -> Self:
        _require_unique([item.id for item in self.diets], "diet")
        return self


class IngredientCatalog(_Source):
    """The whole ingredients file: named citations, then the ingredient nodes."""

    references: dict[KgId, Citation] = Field(min_length=1)
    ingredients: tuple[IngredientDefinition, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_and_cited(self) -> Self:
        _require_unique([item.id for item in self.ingredients], "ingredient")
        unknown = sorted(
            f"{item.id} cites {ref}"
            for item in self.ingredients
            for ref in item.refs
            if ref not in self.references
        )
        if unknown:
            raise ValueError(f"unknown references: {'; '.join(unknown)}")
        return self


class HistoricalSynonym(_Source):
    """An old cookbook name for a modern ingredient, such as "saleratus" for baking soda."""

    term: Alias
    means: KgId
    ref: KgId


class SynonymCatalog(_Source):
    """The historical synonyms file: named citations, then the synonyms.

    These names resolve only when the archive library is imported. Intake parsing never
    sees them, because some are modern words with another meaning: "soda" in a note today
    means a soft drink, not baking soda.
    """

    references: dict[KgId, Citation] = Field(min_length=1)
    synonyms: tuple[HistoricalSynonym, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _cited_and_unique(self) -> Self:
        _require_unique([item.term for item in self.synonyms], "synonym")
        unknown = sorted({item.ref for item in self.synonyms} - set(self.references))
        if unknown:
            raise ValueError(f"unknown references: {', '.join(unknown)}")
        return self
