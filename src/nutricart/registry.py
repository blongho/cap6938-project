# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Name to implementation, through Python entry points.

A package adds a provider by declaring an entry point in the ``nutricart.llm_providers``
group whose value is a factory taking :class:`Settings`. Nothing in this package changes.
"""

from collections.abc import Callable
from importlib.metadata import entry_points
from typing import Final

from nutricart.config import Settings
from nutricart.domain.errors import ConfigError
from nutricart.ports.llm import LLMProvider

LLM_PROVIDERS: Final = "nutricart.llm_providers"
_INVALID = "The configuration is invalid. Each entry in errors names a field or file."


def llm_provider_names() -> tuple[str, ...]:
    """Every installed provider name."""
    return tuple(sorted(point.name for point in entry_points(group=LLM_PROVIDERS)))


def create_llm_provider(settings: Settings) -> LLMProvider:
    """Build the provider ``settings.llm.provider`` names.

    Raises:
        ConfigError: No installed provider has that name.
    """
    points = entry_points(group=LLM_PROVIDERS, name=settings.llm.provider)
    if not points:
        installed = ", ".join(llm_provider_names()) or "none"
        raise ConfigError(
            _INVALID,
            errors={"llm.provider": [f"No provider of that name. Installed: {installed}."]},
        )
    factory: Callable[[Settings], LLMProvider] = next(iter(points)).load()
    return factory(settings)
