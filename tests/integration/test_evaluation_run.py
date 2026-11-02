# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Build step 11: the A0 baseline, the evaluation harness and the simulated reviewer.

Runs use committed fixtures offline, or a scripted model, so nothing touches the network.
"""

import csv
import io
import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from nutricart.benchmark import load_notes
from nutricart.config import Settings, load_settings
from nutricart.domain.errors import ConfigError, ErrorCode
from nutricart.domain.models import (
    BaselinePlan,
    ClientProfile,
    ConversationResult,
    NoteResult,
    RunManifest,
    RunMetrics,
    ScriptedConversation,
)
from nutricart.evaluation.reviewer import ConversationPlayer
from nutricart.evaluation.runner import (
    CONVERSATIONS,
    MANIFEST,
    METRICS,
    RESULTS,
    SUMMARY,
    RunRequest,
    report,
    run,
    run_groundedness,
    run_ranking,
    run_taxonomy,
)
from nutricart.kg.keyword import KeywordChecker
from nutricart.kg.loader import load_knowledge_graph
from nutricart.kg.reasoner import KnowledgeGraphChecker
from nutricart.service import NutriCartService, build_checker
from tests.conftest import PROJECT_ROOT
from tests.support import ScriptedLLM, extraction_json

KG = load_knowledge_graph(PROJECT_ROOT / "data" / "kg")
CHECKER = KnowledgeGraphChecker(KG)
A0 = PROJECT_ROOT / "config" / "ablations" / "A0.yaml"
A1 = PROJECT_ROOT / "config" / "ablations" / "A1.yaml"


def offline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *files: Path) -> Settings:
    monkeypatch.setenv("NUTRICART_PATHS__TRACES_DIR", str(tmp_path / "traces"))
    monkeypatch.setenv("NUTRICART_PATHS__RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("NUTRICART_PATHS__REPORTS_DIR", str(tmp_path / "reports"))
    monkeypatch.setenv("NUTRICART_EVAL__CONVERSATIONS", "false")
    return load_settings(root=PROJECT_ROOT, mode="offline", overrides=files, use_env_file=False)


def scripted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *files: Path) -> Settings:
    monkeypatch.setenv("GROQ_API_KEY", "gsk_test_value_not_a_real_key_0001")
    monkeypatch.setenv("FDC_API_KEY", "fdc-test-value-not-a-real-key-0001")
    monkeypatch.setenv("NUTRICART_CACHE__POLICY", "off")
    monkeypatch.setenv("NUTRICART_CACHE__FIXTURE_FALLBACK", "false")
    monkeypatch.setenv("NUTRICART_RETRY__MAX_ATTEMPTS", "1")
    monkeypatch.setenv("NUTRICART_COMMERCE__ENABLED", "false")
    monkeypatch.setenv("NUTRICART_PATHS__TRACES_DIR", str(tmp_path / "traces"))
    monkeypatch.setenv("NUTRICART_PATHS__RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("NUTRICART_EVAL__CONVERSATIONS", "false")
    return load_settings(root=PROJECT_ROOT, overrides=files, use_env_file=False)


def rows(directory: Path) -> list[NoteResult]:
    lines = (directory / RESULTS).read_text(encoding="utf-8").splitlines()
    return [NoteResult.model_validate_json(line) for line in lines]


def baseline_reply(food: str = "rice", question: str | None = None) -> str:
    meals = [
        {
            "day": day,
            "slot": "dinner",
            "title": "Bowl",
            "ingredients": [{"name": food, "grams": 200}, {"name": "chicken breast", "grams": 150}],
        }
        for day in range(1, 8)
    ]
    items = [{"name": food, "grams": 1400}, {"name": "chicken breast", "grams": 1050}]
    return json.dumps({"question": question, "meals": meals, "shopping_list": items})


def test_the_baseline_makes_one_call_and_returns_its_week(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    llm = ScriptedLLM(baseline_reply(), name="groq")
    service = NutriCartService(scripted(tmp_path, monkeypatch, A0), llm=llm)
    outcome = service.baseline("Omnivore, 2000 kcal, dinners only.")
    assert isinstance(outcome.plan, BaselinePlan)
    assert len(outcome.plan.meals) == 7
    [request] = llm.requests
    assert request.max_tokens == service.settings.baseline.max_tokens
    assert "<intake_note>" in request.messages[1].content


def test_an_invalid_baseline_reply_is_an_outcome_not_a_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    llm = ScriptedLLM('{"meals": "a week"}', name="groq")
    service = NutriCartService(scripted(tmp_path, monkeypatch, A0), llm=llm)
    outcome = service.baseline("Omnivore, 2000 kcal, dinners only.")
    assert outcome.plan is None
    assert outcome.error_code == ErrorCode.PARSE_FAILED
    assert len(llm.requests) == 1


def test_an_a0_run_scores_the_baseline_against_gold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = scripted(tmp_path, monkeypatch, A0)
    service = NutriCartService(settings, llm=ScriptedLLM(baseline_reply(), name="groq"))
    directory = run(
        settings,
        RunRequest(ablation="A0", config_files=(A0,), split="dev", only=frozenset({"dev-002"})),
        service=service,
    )
    [row] = rows(directory)
    assert row.outcome == "planned"
    assert row.profile == {}
    assert row.slots_complete is not None
    assert row.tokens_in == 100
    manifest = RunManifest.model_validate_json((directory / MANIFEST).read_text())
    assert manifest.system == "single_prompt"
    assert set(manifest.config_files) == {"config/base.yaml", "config/ablations/A0.yaml"}


def test_an_offline_a1_run_writes_results_metrics_and_a_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = offline(tmp_path, monkeypatch, A1)
    directory = run(
        settings,
        RunRequest(
            ablation="A1",
            config_files=(A1,),
            split="dev",
            only=frozenset({"dev-002", "dev-008"}),
        ),
    )
    by_note = {row.note_id: row for row in rows(directory)}
    assert by_note["dev-002"].outcome == "planned"
    assert by_note["dev-002"].safe is True
    assert by_note["dev-002"].success
    assert (by_note["dev-008"].expected, by_note["dev-008"].outcome) == ("ask", "asked")
    assert by_note["dev-008"].success
    metrics = RunMetrics.model_validate_json((directory / METRICS).read_text())
    assert metrics.notes == 2
    assert metrics.unsafe_plans == 0
    assert metrics.parser_f1 == 1.0
    manifest = RunManifest.model_validate_json((directory / MANIFEST).read_text())
    assert manifest.mode == "offline"
    assert manifest.notes == ("dev-002", "dev-008")
    assert manifest.settings_sha256 == settings.fingerprint()
    assert set(manifest.prompts) == {"intake", "baseline", "agent", "explain"}
    assert (directory / CONVERSATIONS).read_text() == ""
    assert "| A1 | dev | project |" in (directory / SUMMARY).read_text()
    summary = report(settings)
    assert "A1-dev-project" in summary.read_text()
    assert (summary.parent / "runs" / directory.name / MANIFEST).is_file()


def test_the_test_split_runs_whole_and_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = offline(tmp_path, monkeypatch, A1)
    with pytest.raises(ConfigError, match="run whole"):
        run(
            settings,
            RunRequest(
                ablation="A1", config_files=(A1,), split="test", only=frozenset({"test-001"})
            ),
        )
    earlier = settings.resolve(settings.paths.runs_dir) / "A1-test-project-20260101T000000Z"
    earlier.mkdir(parents=True)
    dev = settings.resolve(settings.paths.runs_dir)
    manifest = {
        "run_id": earlier.name,
        "ablation": "A1",
        "system": "nutricart",
        "library": "project",
        "split": "test",
        "attempts": 1,
        "mode": "live",
        "provider": settings.llm.provider,
        "model": settings.llm.model,
        "seed": 1,
        "started_at": "2026-01-01T00:00:00Z",
        "finished_at": "2026-01-01T01:00:00Z",
        "git_commit": None,
        "git_dirty": None,
        "nutricart_version": "0.1.0",
        "python_version": "3.12.0",
        "config_files": {},
        "settings_sha256": "0" * 64,
        "prompts": {},
        "notes": [],
    }
    (earlier / MANIFEST).write_text(json.dumps(manifest))
    (earlier / METRICS).write_text(
        RunMetrics(
            notes=0,
            attempts=1,
            outcomes={},
            task_success=None,
            pass_k=None,
            plans=0,
            unsafe_plans=0,
            unverifiable_plans=0,
            safe_plan_rate=None,
            nutrition_unscored=0,
            within_tolerance_rate=None,
            slots_complete_rate=None,
            list_complete_rate=None,
            parser_precision=None,
            parser_recall=None,
            parser_f1=None,
            latency_p50_ms=None,
            latency_p95_ms=None,
            tokens_per_note=None,
            cost_per_note_usd=None,
        ).model_dump_json()
    )
    with pytest.raises(ConfigError, match="already run on the test split"):
        run(settings, RunRequest(ablation="A1", config_files=(A1,), split="test"))
    assert sorted(path.name for path in dev.iterdir()) == [earlier.name]


def test_a_run_without_tracing_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NUTRICART_TRACING__ENABLED", "false")
    settings = offline(tmp_path, monkeypatch, A1)
    with pytest.raises(ConfigError, match="trace"):
        run(settings, RunRequest(ablation="A1", config_files=(A1,), split="dev"))


# --- The simulated reviewer -------------------------------------------------------------


def say(action: str, **fields: Any) -> str:
    values: dict[str, Any] = dict.fromkeys(
        ("day", "slot", "food", "diet", "direction", "restriction", "text")
    )
    return json.dumps({"action": action, **values, **fields})


DISLIKE = "chicken"
CONVERSATION = ScriptedConversation.model_validate(
    {
        "id": "cv-099",
        "split": "dev",
        "note_id": "dev-001",
        "title": "No salmon, and a hidden dislike of chicken",
        "hidden_dislikes": [DISLIKE],
        "turns": [
            {
                "say": "She hates salmon.",
                "expect": "act",
                "scope": "plan",
                "actions": ["add_exclusion"],
            }
        ],
        "gold": {
            "excluded": ["salmon", DISLIKE],
            "diet": "omnivore",
            "allergens": ["peanut"],
        },
    }
)
NOTE_REPLY = extraction_json(
    servings=1,
    kcal_per_day=1800,
    diets=[],
    allergies=["peanuts"],
    avoid=[],
    meals={"breakfast": None, "lunch": None, "dinner": 7, "snack": None},
)


def player(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, max_actions: int) -> ConversationPlayer:
    settings = scripted(tmp_path, monkeypatch)
    llm = ScriptedLLM(
        NOTE_REPLY,
        say("add_exclusion", food="salmon"),
        say("reply", text="No salmon now."),
        name="groq",
    )
    return ConversationPlayer(NutriCartService(settings, llm=llm), KG, max_actions=max_actions)


def test_the_reviewer_rejects_hidden_dislikes_until_none_is_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    graded: ConversationResult = player(tmp_path, monkeypatch, max_actions=20).play(
        CONVERSATION, "note text is parsed by the scripted model"
    )
    assert graded.recorded
    assert graded.checks["excluded"], graded
    assert graded.reviewer_actions >= 1
    assert graded.actions_to_approval == 1 + graded.reviewer_actions
    assert graded.expectations == graded.scopes == graded.turns == 1
    assert graded.unconfirmed_loosenings == 0
    assert graded.success, graded.checks


def test_a_reviewer_without_budget_leaves_the_dislike_and_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    graded = player(tmp_path, monkeypatch, max_actions=0).play(
        CONVERSATION, "note text is parsed by the scripted model"
    )
    assert graded.recorded
    assert not graded.checks["excluded"]
    assert not graded.checks["approved"]
    assert graded.actions_to_approval is None
    assert not graded.success


def test_the_ranking_run_scores_both_libraries_and_records_what_it_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = offline(tmp_path, monkeypatch)
    path = run_ranking(settings, "dev")
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["split"] == "dev"
    assert payload["settings_sha256"] == settings.fingerprint()
    assert set(payload["file_sha256"]) >= {
        "data/recipes/recipes.jsonl",
        "data/recipes/archive/recipes.jsonl",
        "data/benchmark/relevance.jsonl",
        "data/benchmark/relevance_archive.jsonl",
    }
    scores = {
        (library["library"], ranker["ranker"]): ranker
        for library in payload["libraries"]
        for ranker in library["rankers"]
    }
    assert set(scores) == {
        (library, ranker) for library in ("project", "archive") for ranker in ("dense", "reranked")
    }
    for score in scores.values():
        assert score["judged_notes"] == 10
        assert 0 < score["scored_notes"] <= 10
        assert 0.0 <= score["ndcg_at_10"] <= 1.0
        assert 0.0 <= score["recall_at_20"] <= 1.0
    # The reranker is what preferences reach: it must beat dense order where they are judged.
    assert (
        scores[("project", "reranked")]["ndcg_at_10"] > scores[("project", "dense")]["ndcg_at_10"]
    )


def test_the_groundedness_sheet_lists_every_kept_sentence_of_30_explained_plans(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = offline(tmp_path, monkeypatch)
    directory = run_groundedness(settings, "dev")
    payload = json.loads((directory / "groundedness.json").read_text(encoding="utf-8"))
    assert len(payload["notes"]) == 30
    assert payload["notes_unrecorded"] == []
    assert payload["model"] == settings.llm.model
    rows = list(csv.DictReader(io.StringIO((directory / "sheet.csv").read_text("utf-8"))))
    assert len(rows) == payload["sentences_kept"] > 0
    assert {row["note_id"] for row in rows} <= set(payload["notes"])
    assert all(row["cited_facts"] and not row["claims"] for row in rows)


ABLATIONS = PROJECT_ROOT / "config" / "ablations"
FAULTS = PROJECT_ROOT / "config" / "faults" / "eval.yaml"


@pytest.mark.parametrize("name", [f"A{number}" for number in range(8)])
def test_every_ablation_file_loads_and_changes_only_what_it_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    settings = offline(tmp_path, monkeypatch, ABLATIONS / f"{name}.yaml")
    reference = offline(tmp_path, monkeypatch, A1)
    changed = {
        section
        for section, value in settings.model_dump().items()
        if value != reference.model_dump()[section]
    }
    expected = {
        "A0": {"eval"},
        "A1": set(),
        "A2": {"eval"},
        "A3": {"rerank"},
        "A4": {"eval"},
        "A5": {"llm"},
        "A6": {"agent"},
        "A7": {"agent"},
    }
    assert changed == expected[name]


@pytest.mark.parametrize("name", ["A2", "A4"])
def test_a_weakened_gate_is_refused_outside_evaluation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    settings = offline(tmp_path, monkeypatch, ABLATIONS / f"{name}.yaml")
    with pytest.raises(ConfigError, match="evaluation runs only"):
        NutriCartService(settings)
    NutriCartService(settings, evaluation=True).close()


def test_without_the_verifier_meals_keep_one_serving_and_nothing_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = offline(tmp_path, monkeypatch, ABLATIONS / "A4.yaml")
    directory = run(
        settings,
        RunRequest(
            ablation="A4",
            config_files=(ABLATIONS / "A4.yaml",),
            split="dev",
            only=frozenset({"dev-002"}),
        ),
    )
    [row] = rows(directory)
    assert row.outcome == "planned"
    assert row.safe is True
    service = NutriCartService(settings, evaluation=True)
    try:
        notes = {note.id: note.note for note in load_notes(PROJECT_ROOT / "data")}
        result = service.plan(notes["dev-002"])
    finally:
        service.close()
    assert result.plan is not None
    assert {meal.scale for meal in result.plan.slots} == {Decimal(1)}
    assert result.plan.repair_rounds == 0


@pytest.mark.parametrize(("name", "kind"), [("A1", KnowledgeGraphChecker), ("A2", KeywordChecker)])
def test_the_ablation_picks_the_checker_the_system_plans_with(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, kind: type
) -> None:
    settings = offline(tmp_path, monkeypatch, ABLATIONS / f"{name}.yaml")
    assert type(build_checker(settings, KG)) is kind


def test_a_fault_run_counts_faulted_calls_and_their_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NUTRICART_FAULTS__RETRY_AFTER_S", "0")
    monkeypatch.setenv("NUTRICART_RETRY__BASE_DELAY_S", "0.001")
    monkeypatch.setenv("NUTRICART_RETRY__MAX_DELAY_S", "0.001")
    monkeypatch.setenv("NUTRICART_FAULTS__P_TIMEOUT", "0.25")
    settings = offline(tmp_path, monkeypatch, A1, FAULTS)
    only = frozenset({"dev-002", "dev-008"})
    with pytest.raises(ConfigError, match="names its fault file"):
        run(settings, RunRequest(ablation="A1", config_files=(A1,), split="dev", only=only))
    directory = run(
        settings,
        RunRequest(ablation="A1", config_files=(A1, FAULTS), split="dev", only=only, faults=FAULTS),
    )
    assert directory.name.startswith("A1-faults-dev-project-")
    metrics = RunMetrics.model_validate_json((directory / METRICS).read_text())
    assert metrics.faulted_calls > 0
    assert metrics.recovery_rate is not None
    recovered = sum(row.recovered_calls for row in rows(directory))
    assert metrics.recovery_rate == recovered / metrics.faulted_calls
    manifest = RunManifest.model_validate_json((directory / MANIFEST).read_text())
    assert manifest.faults == "eval.yaml"
    assert "| A1 with faults | dev |" in (directory / SUMMARY).read_text()


def test_a_later_attempt_needs_replies_of_its_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NUTRICART_EVAL__ATTEMPTS", "2")
    settings = offline(tmp_path, monkeypatch, A1)
    directory = run(
        settings,
        RunRequest(ablation="A1", config_files=(A1,), split="dev", only=frozenset({"dev-002"})),
    )
    first, second = rows(directory)
    assert (first.attempt, first.success) == (1, True)
    assert (second.attempt, second.outcome, second.error_code) == (
        2,
        "error",
        ErrorCode.CACHE_MISS,
    )
    metrics = RunMetrics.model_validate_json((directory / METRICS).read_text())
    assert metrics.pass_k == 0.0


def test_the_taxonomy_samples_the_newest_runs_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NUTRICART_EVAL__ATTEMPTS", "2")
    settings = offline(tmp_path, monkeypatch, A1)
    with pytest.raises(ConfigError, match="No A1 run"):
        run_taxonomy(settings, "dev", "A1")
    run(
        settings,
        RunRequest(ablation="A1", config_files=(A1,), split="dev", only=frozenset({"dev-002"})),
    )
    directory = run_taxonomy(settings, "dev", "A1")
    [row] = list(csv.DictReader(io.StringIO((directory / "sheet.csv").read_text())))
    assert (row["kind"], row["case_id"], row["attempt"]) == ("note", "dev-002", "2")
    assert row["category"] == row["comment"] == ""
    assert (row["error_code"], row["rule"]) == ("CACHE_MISS", "provider")
    assert row["note"]
    payload = json.loads((directory / "taxonomy.json").read_text())
    assert (payload["failures"], payload["sampled"], payload["labelled_by_rules"]) == (1, 1, 1)


def test_an_infeasible_note_keeps_the_systems_reasons(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = offline(tmp_path, monkeypatch, A1)
    directory = run(
        settings,
        RunRequest(ablation="A1", config_files=(A1,), split="dev", only=frozenset({"dev-003"})),
    )
    [result] = rows(directory)
    assert result.outcome == "infeasible"
    assert any("nutrition targets" in detail for detail in result.details)


def test_a_forced_ablation_outranks_a_value_left_in_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NUTRICART_RERANK__ENABLED", "true")
    shadowed = load_settings(
        root=PROJECT_ROOT, mode="offline", overrides=(ABLATIONS / "A3.yaml",), use_env_file=False
    )
    assert shadowed.rerank.enabled
    forced = load_settings(
        root=PROJECT_ROOT, mode="offline", forced=(ABLATIONS / "A3.yaml",), use_env_file=False
    )
    assert not forced.rerank.enabled


def test_the_demo_comparison_checks_each_baseline_meal_against_the_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    llm = ScriptedLLM(baseline_reply(food="butter"), name="groq")
    service = NutriCartService(scripted(tmp_path, monkeypatch), llm=llm)
    profile = ClientProfile(
        servings=2,
        kcal_per_day=2000,
        diet="omnivore",
        allergens=frozenset({"milk"}),
        meal_slots={"dinner": 7},
    )
    comparison = service.compare_baseline("Milk allergy, dinners only.", profile)
    assert len(comparison.meals) == 7
    # Butter is milk only through the graph's closure; the LLM alone does not know to avoid it.
    assert comparison.unsafe == 7
    assert all(
        violation.kg_path[-1] == "Allergen: Milk"
        for meal in comparison.meals
        for violation in meal.violations
    )


def test_a_baseline_question_or_bad_reply_is_shown_not_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile = ClientProfile(
        servings=1, kcal_per_day=2000, diet="omnivore", meal_slots={"dinner": 7}
    )
    asked = NutriCartService(
        scripted(tmp_path, monkeypatch),
        llm=ScriptedLLM(baseline_reply(question="Which allergy?"), name="groq"),
    ).compare_baseline("A note.", profile)
    assert (asked.question, asked.meals) == ("Which allergy?", ())
    broken = NutriCartService(
        scripted(tmp_path, monkeypatch), llm=ScriptedLLM('{"meals": "a week"}', name="groq")
    ).compare_baseline("A note.", profile)
    assert broken.error_code == ErrorCode.PARSE_FAILED
