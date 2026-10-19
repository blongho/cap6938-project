# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Prompt templates, versioned with the code and hashed into every request.

Templates are plain text for a language model, never HTML, so autoescaping is off. Untrusted
text, such as an intake note, is only ever passed in as a variable. Jinja never evaluates a
variable's content, so a note cannot inject template syntax.
"""

import hashlib
from dataclasses import dataclass
from typing import Final

import jinja2

_ENVIRONMENT: Final = jinja2.Environment(
    loader=jinja2.PackageLoader("nutricart", "prompts"),
    undefined=jinja2.StrictUndefined,
    autoescape=False,  # noqa: S701 - plain text for a language model, never HTML
    keep_trailing_newline=False,
    trim_blocks=True,
    lstrip_blocks=True,
)


@dataclass(frozen=True, slots=True)
class Prompt:
    """One template and the SHA-256 of its source, which identifies its version."""

    name: str
    sha256: str
    template: jinja2.Template

    def render(self, **variables: object) -> str:
        """Render the template; a missing variable raises instead of rendering blank."""
        return self.template.render(**variables).strip()


def load_prompt(name: str) -> Prompt:
    """Load a template from this package by file name."""
    source, _, _ = _ENVIRONMENT.loader.get_source(_ENVIRONMENT, name)  # type: ignore[union-attr]
    return Prompt(
        name=name,
        sha256=hashlib.sha256(source.encode("utf-8")).hexdigest(),
        template=_ENVIRONMENT.get_template(name),
    )


def combined_hash(*prompts: Prompt) -> str:
    """One hash for the set of templates a request was built from."""
    joined = "\n".join(f"{prompt.name}:{prompt.sha256}" for prompt in prompts)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()
