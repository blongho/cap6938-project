# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Schema of the recipe-tag vocabulary in ``data/recipes/tags.yaml``.

It lives apart from ``models.py`` for the same reason as the knowledge-graph schemas: codegen
reads it to produce ``vocabulary.py``, which ``models.py`` imports. It imports nothing from
the rest of the package.
"""

from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, StringConstraints, model_validator

TagId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=40)]
TagWord = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, to_lower=True, pattern=r"^[a-z0-9]+(?: [a-z0-9]+)*$", max_length=40
    ),
]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]


class _Source(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class TagDefinition(_Source):
    """One recipe tag and the words a note or request may use for it."""

    id: TagId
    label: Text
    words: tuple[TagWord, ...] = ()

    @model_validator(mode="after")
    def _distinct_words(self) -> Self:
        if len(set(self.words)) != len(self.words):
            raise ValueError(f"tag {self.id} lists a word twice")
        return self


class TagCatalog(_Source):
    """Every recipe tag, in display order."""

    tags: tuple[TagDefinition, ...]

    @model_validator(mode="after")
    def _unique_ids(self) -> Self:
        ids = [tag.id for tag in self.tags]
        if len(set(ids)) != len(ids):
            raise ValueError("tag ids must be unique")
        return self
