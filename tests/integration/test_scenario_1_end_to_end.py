# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Build step 7 acceptance: scenario 1 runs end to end offline, from note to matched list.

Nothing here reaches a network. The note's parse, the recipe vectors, the nutrient table and
the store's invented products are all committed, and the store adapter is replaced by one
that fails if it is ever called.
"""

import csv
import io
import logging
from pathlib import Path

import pytest

from nutricart.benchmark import load_notes
from nutricart.config import Settings, load_settings
from nutricart.domain.models import ProductSearchResult, StoreLocationId, SwapRecipe
from nutricart.observability.context import step_listener
from nutricart.service import NutriCartService
from tests.conftest import PROJECT_ROOT

SCENARIO_1 = {note.id: note for note in load_notes(PROJECT_ROOT / "data", "dev")}["dev-001"].note


class Unreachable:
    @property
    def name(self) -> str:
        return "kroger"

    def search(
        self, term: str, *, location_id: StoreLocationId | None, limit: int
    ) -> ProductSearchResult:
        raise AssertionError("offline mode reached the store")


@pytest.fixture
def offline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setenv("NUTRICART_PATHS__TRACES_DIR", str(tmp_path / "traces"))
    return load_settings(root=PROJECT_ROOT, mode="offline", use_env_file=False)


def test_scenario_1_is_planned_listed_and_matched(offline: Settings) -> None:
    service = NutriCartService(offline, commerce=Unreachable())
    result = service.plan(SCENARIO_1)

    assert result.status == "ok", result.details
    assert result.plan is not None
    assert not result.plan.deviations
    assert len(result.plan.days) == 7
    assert result.violations == ()
    assert result.shopping_list is not None
    assert result.commerce is not None
    assert result.warnings == ()
    assert all(match.matched for match in result.commerce.matches)
    items = {item.kg_id for item in result.shopping_list.items}
    assert "spinach" not in items
    assert "water" not in items

    rows = list(csv.DictReader(io.StringIO(service.shopping_csv(result))))
    assert len(rows) == len(result.shopping_list.items)
    assert all(row["store_product_id"].startswith("demo-") for row in rows)

    spans = service.trace(result.trace_id)
    service.close()
    steps = [span["step"] for span in spans]
    for step in ("parse", "retrieve", "filter", "select", "portions", "verify", "list"):
        assert f"step.{step}" in steps
    assert steps[-1] == "run"
    assert steps.count("commerce.search") == len(rows)
    assert {span["trace_id"] for span in spans} == {result.trace_id}
    assert SCENARIO_1 not in str(spans)


def test_ambiguous_and_infeasible_notes_end_in_their_status(offline: Settings) -> None:
    service = NutriCartService(offline, commerce=Unreachable())
    statuses = {note.id: service.plan(note.note).status for note in service.example_notes()}
    service.close()
    assert statuses["dev-001"] == "ok"
    assert statuses["dev-008"] == "needs_clarification"
    assert all(status != "error" for status in statuses.values())


def test_an_unrecorded_note_offline_is_an_error_with_a_code(offline: Settings) -> None:
    service = NutriCartService(offline, commerce=Unreachable())
    result = service.plan("Vegan, 2,100 kcal, dinners only, no soy. Written just for this test.")
    service.close()
    assert result.status == "error"
    assert result.error_code is not None
    assert result.error_code.value == "CACHE_MISS"


def test_each_run_logs_its_duration_without_the_note(
    offline: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="nutricart.service")
    service = NutriCartService(offline, commerce=Unreachable())
    result = service.plan(SCENARIO_1)
    service.close()

    [fields] = [
        getattr(record, "fields", {})
        for record in caplog.records
        if record.getMessage() == "run.completed"
    ]
    assert fields["status"] == "ok"
    assert fields["mode"] == "offline"
    assert fields["trace_id"] == result.trace_id
    assert fields["duration_ms"] > 0
    assert SCENARIO_1 not in str(caplog.records)


def test_a_swap_searches_the_store_only_for_items_it_changed(offline: Settings) -> None:
    service = NutriCartService(offline, commerce=Unreachable())
    result, view = service.start_session(SCENARIO_1)
    assert view is not None
    assert result.shopping_list is not None
    turn = service.apply(view.id, SwapRecipe(day=5, slot="dinner"))
    after = turn.session.current.result
    spans = service.trace(after.trace_id)
    service.close()

    assert after.status == "ok"
    assert after.commerce is not None
    assert all(match.matched for match in after.commerce.matches)
    searches = [span for span in spans if span["step"] == "commerce.search"]
    assert 0 < len(searches) < len(result.shopping_list.items) // 2


def test_each_step_is_reported_as_it_starts(offline: Settings) -> None:
    service = NutriCartService(offline, commerce=Unreachable())
    steps: list[str] = []
    with step_listener(steps.append):
        service.plan(SCENARIO_1)
    service.close()
    service.plan(SCENARIO_1)  # Without a listener nothing is reported, and nothing breaks.

    first = list(dict.fromkeys(steps))
    assert first[:3] == ["parse", "constraints", "feasibility"]
    assert first[-2:] == ["list", "commerce"]
    assert {"retrieve", "filter", "select", "portions", "verify"} <= set(first)
