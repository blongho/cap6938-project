# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Demo scenarios 2 to 5 run offline from committed data, with no keys and no network.

Scenario 5 replays the recorded revision conversation (``cv-001``). Its requests include the
plan as the agent saw it, so any change to planning, the tools or the prompts that changes a
request makes this test fail with a cache miss. Re-record it then with
``uv run nox -s record -- conversations --only cv-001``.
"""

import time
from pathlib import Path

import pytest

from nutricart.benchmark import load_conversations
from nutricart.config import Settings, load_settings
from nutricart.domain.models import DemoScenario, PlanResult, SessionView
from nutricart.kg.loader import load_knowledge_graph
from nutricart.kg.reasoner import KnowledgeGraphChecker
from nutricart.service import NutriCartService
from tests.conftest import PROJECT_ROOT

DATA = PROJECT_ROOT / "data"
CHECKER = KnowledgeGraphChecker(load_knowledge_graph(DATA / "kg"))
BUDGET_S = 15.0


@pytest.fixture
def offline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setenv("NUTRICART_PATHS__TRACES_DIR", str(tmp_path / "traces"))
    return load_settings(root=PROJECT_ROOT, mode="offline", use_env_file=False)


def scenario(service: NutriCartService, scenario_id: str) -> DemoScenario:
    return next(item for item in service.scenarios() if item.id == scenario_id)


def test_scenario_2_rejects_the_whey_pancakes_citing_the_graph(offline: Settings) -> None:
    service = NutriCartService(offline)
    result = service.plan(scenario(service, "hidden-allergen").note or "")
    assert result.status == "ok"
    assert result.profile is not None
    assert result.profile.preferences == {"high-protein"}
    whey = [v for v in result.rejected if v.recipe_id == "banana-protein-pancakes"]
    assert [v.kg_path for v in whey] == [("Whey", "Milk", "Allergen: Milk")]
    assert result.plan is not None
    milk = CHECKER.members("milk")
    planned = {meal.recipe_id for meal in result.plan.slots}
    assert not any(
        line.kg_id in milk for rid in planned for line in service.recipes[rid].ingredients
    )


def test_scenario_4_recovers_from_the_injected_faults(offline: Settings) -> None:
    demo = load_settings(
        root=PROJECT_ROOT,
        mode="offline",
        forced=(offline.resolve(offline.ui.fault_config),),
        use_env_file=False,
    )
    service = NutriCartService(demo)
    chosen = scenario(service, "faults")
    assert chosen.faults
    started = time.perf_counter()
    result = service.plan(chosen.note or "")
    assert time.perf_counter() - started < BUDGET_S
    assert result.status == "ok"
    assert result.commerce is not None
    spans = service.trace(result.trace_id)
    events = [
        (str(span["step"]).split(".")[0], event["name"])
        for span in spans
        if isinstance(span["events"], list)
        for event in span["events"]
        if isinstance(event, dict)
    ]
    # The model and the store each fail twice, are retried twice and recover.
    for port in ("llm", "commerce"):
        assert events.count((port, "fault.injected")) >= 2, port
        assert events.count((port, "retry")) >= 2, port
    assert all(span["status"] != "error" for span in spans)


def test_scenario_3_asks_which_restriction_to_relax(offline: Settings) -> None:
    service = NutriCartService(offline)
    result = service.plan(scenario(service, "conflict").note or "")
    assert result.status == "needs_clarification"
    assert result.plan is None
    assert result.clarification is not None
    assert "the exclusion of legume" in result.clarification
    assert any(detail.startswith("Only 2 safe lunch recipes") for detail in result.details)


def test_scenario_5_replays_the_revision_conversation(offline: Settings) -> None:
    service = NutriCartService(offline)
    demo = scenario(service, "revision")
    [script] = [item for item in load_conversations(DATA) if item.id == demo.conversation]
    started = time.perf_counter()
    first, view = service.start_session(demo.note or "")
    assert view is not None
    assert first.status == "ok"
    assert service.suggestions(demo.note or "") == tuple(
        turn.say for turn in script.turns if turn.say
    )
    for turn in script.turns:
        assert turn.say is not None
        reply = service.revise(view.id, turn.say)
        assert not reply.needs_live, f"not recorded: {turn.say}"
        view = reply.session
    elapsed = time.perf_counter() - started
    assert elapsed < BUDGET_S
    assert_final_state(service, view, first_week=first)


def assert_final_state(
    service: NutriCartService, view: SessionView, *, first_week: PlanResult
) -> None:
    assert first_week.plan is not None
    final = view.current.result
    assert final.status == "ok"
    assert final.plan is not None
    assert final.profile is not None
    before = {(m.day, m.slot): m.recipe_id for m in first_week.plan.slots}
    after = {(m.day, m.slot): m.recipe_id for m in final.plan.slots}
    salmon = CHECKER.members("salmon")
    assert not any(
        line.kg_id in salmon for rid in after.values() for line in service.recipes[rid].ingredients
    )
    assert after[(3, "dinner")] == before[(3, "dinner")]
    energy_before = {day.day: day.totals.kcal for day in first_week.plan.days}
    energy_after = {day.day: day.totals.kcal for day in final.plan.days}
    assert energy_after[2] < energy_before[2]
    # The loosening waits: the allergy stays until the dietitian clicks.
    assert final.profile.allergens == {"peanut"}
    assert [(item.restriction, item.target) for item in view.pending] == [("allergen", "peanut")]
