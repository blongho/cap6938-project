# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Offline product search replays invented products through the same chain as live search."""

import json
from pathlib import Path

import pytest

from nutricart.codegen import COMMERCE_FIXTURES_PATH, render_commerce_fixtures
from nutricart.config import Settings, load_settings
from nutricart.domain.errors import CacheMiss
from nutricart.domain.models import ProductSearchResult, StoreLocationId
from nutricart.kg.loader import load_knowledge_graph, normalize_name
from nutricart.middleware.commerce import ManagedCommerce, search_key
from nutricart.middleware.stack import build_fixture_store, build_invoker
from nutricart.recipes.library import RECIPES_FILE, load_recipes
from nutricart.shopping.catalogue import CATALOGUE_FILE, load_catalogue, search_results
from nutricart.shopping.match import parse_size
from tests.conftest import PROJECT_ROOT

CATALOGUE = load_catalogue(PROJECT_ROOT / "data" / CATALOGUE_FILE)


class Unreachable:
    """A store that must never be called: offline mode answers from fixtures."""

    @property
    def name(self) -> str:
        return "kroger"

    def search(
        self, term: str, *, location_id: StoreLocationId | None, limit: int
    ) -> ProductSearchResult:
        raise AssertionError("offline search reached the store")


@pytest.fixture
def offline() -> Settings:
    return load_settings(root=PROJECT_ROOT, mode="offline", use_env_file=False)


def managed(settings: Settings) -> ManagedCommerce:
    invoker = build_invoker(
        settings, "commerce", tracer=None, cache_store=build_fixture_store(settings)
    )
    return ManagedCommerce(Unreachable(), invoker)


def test_offline_search_replays_the_catalogue_without_the_store(offline: Settings) -> None:
    commerce = offline.commerce
    result = managed(offline).search(
        "egg", location_id=commerce.location_id or None, limit=commerce.search_limit
    )
    assert result.products
    assert all(product.product_id.startswith("demo-") for product in result.products)


def test_a_term_outside_the_catalogue_is_a_cache_miss(offline: Settings) -> None:
    with pytest.raises(CacheMiss):
        managed(offline).search("dragon fruit", location_id=None, limit=10)


def test_the_key_covers_every_argument() -> None:
    base = search_key("kroger", "egg", location_id=None, limit=10)
    assert base == search_key("kroger", "egg", location_id=None, limit=10)
    assert base != search_key("kroger", "egg", location_id="01400943", limit=10)
    assert base != search_key("kroger", "egg", location_id=None, limit=5)
    assert base != search_key("other", "egg", location_id=None, limit=10)


def test_the_catalogue_stocks_every_ingredient_the_library_buys(offline: Settings) -> None:
    kg = load_knowledge_graph(PROJECT_ROOT / "data" / "kg")
    bought = {
        normalize_name(kg.buy_name(line.kg_id))
        for recipe in load_recipes(PROJECT_ROOT / "data" / RECIPES_FILE)
        for line in recipe.ingredients
        if line.kg_id and line.kg_id not in offline.shopping.not_bought
    }
    assert bought == set(CATALOGUE.products)


def test_every_invented_product_has_a_unique_id_and_a_readable_size() -> None:
    products = [p for result in search_results(CATALOGUE).values() for p in result.products]
    assert len({product.product_id for product in products}) == len(products)
    assert all(parse_size(product.size) is not None for product in products)


def test_rendered_fixtures_are_committed(offline: Settings) -> None:
    rendered = render_commerce_fixtures(PROJECT_ROOT)
    directory = PROJECT_ROOT / COMMERCE_FIXTURES_PATH
    assert {path.name for path in directory.glob("*.json")} == set(rendered)
    sample = json.loads(next(iter(rendered.values())))
    assert sample["namespace"] == "commerce.search"
    assert Path(directory / f"{sample['request_sha256']}.json").is_file()
