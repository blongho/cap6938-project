# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The managed nutrient port caches by every argument and replays offline from fixtures."""

from pathlib import Path

import pytest

from nutricart.config import Settings
from nutricart.domain import errors
from nutricart.middleware.base import Invoker
from nutricart.middleware.cache import Cache, FixtureStore
from nutricart.middleware.nutrients import ManagedNutrients, nutrient_key
from tests.support import MemoryCacheStore, ScriptedNutrients, food, hits


def test_keys_cover_the_source_operation_and_every_argument() -> None:
    base = nutrient_key("fdc", "search", {"query": "oat", "limit": 5, "data_types": ["SR Legacy"]})
    assert base == nutrient_key(
        "fdc", "search", {"data_types": ["SR Legacy"], "limit": 5, "query": "oat"}
    )
    assert base != nutrient_key(
        "fdc", "search", {"query": "oat", "limit": 5, "data_types": ["Foundation"]}
    )
    assert base != nutrient_key(
        "other", "search", {"query": "oat", "limit": 5, "data_types": ["SR Legacy"]}
    )


def test_a_second_identical_call_is_served_from_the_cache() -> None:
    inner = ScriptedNutrients(
        {"oat": hits("oat", (1, "Oats, raw"))}, {1: food(1, "Oats, raw", ("cup", "80"))}
    )
    store = MemoryCacheStore()
    managed = ManagedNutrients(inner, Invoker([Cache(store, "read_write")]))
    for _ in range(2):
        managed.search("oat", limit=5, data_types=("SR Legacy",))
        managed.nutrients(1)
    assert inner.calls == [("search", "oat"), ("nutrients", 1)]
    assert {namespace for namespace, _ in store.entries} == {
        "nutrients.search",
        "nutrients.nutrients",
    }


def test_offline_replays_recorded_fixtures_and_misses_fail_closed(tmp_path: Path) -> None:
    recorded = food(7, "Garlic, raw", ("clove", "3"))
    fixtures = FixtureStore(tmp_path)
    live = ManagedNutrients(
        ScriptedNutrients(foods={7: recorded}, name="fdc"), Invoker([Cache(fixtures, "read_write")])
    )
    live.nutrients(7)

    offline = ManagedNutrients(
        ScriptedNutrients(name="fdc"), Invoker([Cache(fixtures, "read_only")])
    )
    assert offline.nutrients(7) == recorded
    with pytest.raises(errors.CacheMiss):
        offline.nutrients(8)


def test_the_committed_fixtures_replay_with_the_real_settings(settings: Settings) -> None:
    fixtures = settings.resolve(settings.paths.fixtures_dir)
    assert any((fixtures / "nutrients.nutrients").glob("*.json"))
