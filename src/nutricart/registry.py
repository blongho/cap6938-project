# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Name to implementation, through Python entry points.

A package adds a provider by declaring an entry point in the ``nutricart.llm_providers``,
``nutricart.nutrient_sources`` or ``nutricart.commerce`` group whose value is a factory taking
:class:`Settings`. Nothing in this package changes.
"""

from collections.abc import Callable
from importlib.metadata import entry_points
from typing import Any, Final

from nutricart.config import Settings
from nutricart.domain.errors import ConfigError
from nutricart.ports.commerce import CommercePort
from nutricart.ports.llm import LLMProvider
from nutricart.ports.nutrients import NutrientSource

LLM_PROVIDERS: Final = "nutricart.llm_providers"
NUTRIENT_SOURCES: Final = "nutricart.nutrient_sources"
COMMERCE: Final = "nutricart.commerce"
_INVALID = "The configuration is invalid. Each entry in errors names a field or file."


def llm_provider_names() -> tuple[str, ...]:
    """Every installed provider name."""
    return _names(LLM_PROVIDERS)


def nutrient_source_names() -> tuple[str, ...]:
    """Every installed nutrient-source name."""
    return _names(NUTRIENT_SOURCES)


def commerce_names() -> tuple[str, ...]:
    """Every installed store name."""
    return _names(COMMERCE)


def create_llm_provider(settings: Settings) -> LLMProvider:
    """Build the provider ``settings.llm.provider`` names.

    Raises:
        ConfigError: No installed provider has that name.
    """
    factory: Callable[[Settings], LLMProvider] = _factory(
        LLM_PROVIDERS, settings.llm.provider, "llm.provider"
    )
    return factory(settings)


def create_nutrient_source(settings: Settings) -> NutrientSource:
    """Build the source ``settings.nutrition.source`` names.

    Raises:
        ConfigError: No installed source has that name.
    """
    factory: Callable[[Settings], NutrientSource] = _factory(
        NUTRIENT_SOURCES, settings.nutrition.source, "nutrition.source"
    )
    return factory(settings)


def create_commerce(settings: Settings) -> CommercePort:
    """Build the store ``settings.commerce.provider`` names.

    Raises:
        ConfigError: No installed store has that name.
    """
    factory: Callable[[Settings], CommercePort] = _factory(
        COMMERCE, settings.commerce.provider, "commerce.provider"
    )
    return factory(settings)


def _names(group: str) -> tuple[str, ...]:
    return tuple(sorted(point.name for point in entry_points(group=group)))


def _factory(group: str, name: str, setting: str) -> Callable[[Settings], Any]:
    points = entry_points(group=group, name=name)
    if not points:
        installed = ", ".join(_names(group)) or "none"
        raise ConfigError(
            _INVALID, errors={setting: [f"No provider of that name. Installed: {installed}."]}
        )
    factory: Callable[[Settings], Any] = next(iter(points)).load()
    return factory
