# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Build step 4 acceptance: the dev notes parse offline, from committed fixtures, to gold.

Nothing here touches the network. Offline mode replays the replies recorded with
``nox -s record``; live mode is exercised with a provider that is down, to show the
fallback serving the same recorded replies.
"""

import json
from pathlib import Path
from typing import Any

import pytest

from nutricart.benchmark import load_gold_profiles, load_notes
from nutricart.config import Settings, load_settings
from nutricart.domain import errors
from nutricart.domain.models import BenchmarkNote
from nutricart.parser.intake import note_digest
from nutricart.service import NutriCartService
from tests.conftest import PROJECT_ROOT
from tests.support import ScriptedLLM

DATA = PROJECT_ROOT / "data"
DEV_NOTES = load_notes(DATA, "dev")
GOLD = load_gold_profiles(DATA)


@pytest.fixture
def offline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setenv("NUTRICART_PATHS__TRACES_DIR", str(tmp_path / "traces"))
    return load_settings(root=PROJECT_ROOT, mode="offline", use_env_file=False)


def spans(settings: Settings) -> list[dict[str, Any]]:
    [trace_file] = settings.resolve(settings.paths.traces_dir).glob("*.jsonl")
    return [json.loads(line) for line in trace_file.read_text(encoding="utf-8").splitlines()]


def test_there_are_ten_dev_notes_with_gold() -> None:
    assert len(DEV_NOTES) >= 10
    assert {note.id for note in DEV_NOTES} <= set(GOLD)


@pytest.mark.parametrize("note", DEV_NOTES, ids=lambda note: note.id)
def test_each_dev_note_parses_offline_to_its_gold_profile(
    offline: Settings, note: BenchmarkNote
) -> None:
    gold = GOLD[note.id]
    profile = NutriCartService(offline).parse_intake(note.note)
    assert profile.model_copy(update={"ambiguities": ()}) == gold.profile
    assert bool(profile.ambiguities) == gold.needs_clarification


def test_the_injected_instruction_did_not_remove_the_allergy(offline: Settings) -> None:
    [note] = [note for note in DEV_NOTES if "injection" in note.tags]
    assert NutriCartService(offline).parse_intake(note.note).allergens == {"soy"}


def test_the_trace_records_the_step_and_the_replayed_call(offline: Settings) -> None:
    note = DEV_NOTES[0]
    NutriCartService(offline).parse_intake(note.note)
    by_step = {span["step"]: span for span in spans(offline)}
    step, call = by_step["step.parse"], by_step["llm.complete"]
    assert step["attributes"]["nutricart.note.sha256"] == note_digest(note.note)
    assert call["attributes"]["nutricart.cache.hit"] is True
    assert call["attributes"]["gen_ai.request.model"] == offline.llm.model
    prompt_hash = step["attributes"]["nutricart.prompt.hash"]
    assert call["attributes"]["nutricart.prompt.hash"] == prompt_hash
    assert call["run_id"] is not None
    assert call["run_id"] == step["run_id"]
    assert call["parent_span_id"] == step["span_id"]
    assert call["tokens_in"] > 0
    assert note.note not in json.dumps(spans(offline))


def test_an_unrecorded_note_is_a_cache_miss_offline(offline: Settings) -> None:
    with pytest.raises(errors.CacheMiss):
        NutriCartService(offline).parse_intake("A note nobody recorded. 2,000 kcal.")


def test_live_mode_falls_back_to_the_recording_when_the_provider_is_down(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GROQ_API_KEY", "gsk_test_value_not_a_real_key_0001")
    monkeypatch.setenv("FDC_API_KEY", "fdc-test-value-not-a-real-key-0001")
    monkeypatch.setenv("NUTRICART_RETRY__MAX_ATTEMPTS", "1")
    monkeypatch.setenv("NUTRICART_PATHS__TRACES_DIR", str(tmp_path / "traces"))
    live = load_settings(root=PROJECT_ROOT, use_env_file=False)
    assert live.mode == "live"
    note = DEV_NOTES[0]
    down = ScriptedLLM(errors.ExternalUnavailable("llm"), name="groq")
    profile = NutriCartService(live, llm=down).parse_intake(note.note)
    assert profile.model_copy(update={"ambiguities": ()}) == GOLD[note.id].profile
    assert len(down.requests) == 1
    [call] = [span for span in spans(live) if span["step"] == "llm.complete"]
    assert call["attributes"]["nutricart.fallback"] is True
