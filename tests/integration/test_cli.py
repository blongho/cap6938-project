# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The command line plans through the service, and its exit status says how a run ended."""

import io
import json
from functools import partial
from pathlib import Path

import pytest

from nutricart.benchmark import load_notes
from nutricart.config import load_settings
from nutricart.interfaces.cli import __main__ as cli
from tests.conftest import PROJECT_ROOT

NOTES = {note.id: note.note for note in load_notes(PROJECT_ROOT / "data")}


@pytest.fixture(autouse=True)
def offline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NUTRICART_MODE", "offline")
    monkeypatch.setenv("NUTRICART_PATHS__TRACES_DIR", str(tmp_path / "traces"))
    # The developer's .env must not decide what the test runs.
    monkeypatch.setattr(
        cli, "load_settings", partial(load_settings, root=PROJECT_ROOT, use_env_file=False)
    )


def test_a_benchmark_note_is_planned_and_printed(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["plan", "--note-id", "dev-001"]) == cli.EXIT_PLANNED
    out = capsys.readouterr().out
    assert out.startswith("ok · trace ")
    assert "The week" in out
    assert "Shopping list" in out


def test_json_output_is_the_whole_result(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "note.txt"
    path.write_text(NOTES["dev-001"], encoding="utf-8")
    assert cli.main(["plan", "--file", str(path), "--json"]) == cli.EXIT_PLANNED
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "ok"
    assert len(result["plan"]["slots"]) == 21


def test_a_note_read_from_stdin_that_needs_an_answer_exits_3(
    capsys: pytest.CaptureFixture[str],
) -> None:
    status = cli.main(["plan", "--file", "-"], stdin=io.StringIO(NOTES["dev-008"]))
    assert status == cli.EXIT_QUESTION
    assert "Question: " in capsys.readouterr().out


def test_an_infeasible_week_exits_1(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["plan", "--note-id", "dev-003"]) == cli.EXIT_NO_PLAN
    assert capsys.readouterr().out.startswith("infeasible")


def test_usage_errors_exit_2_and_say_why(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["plan", "--note-id", "dev-999"]) == cli.EXIT_USAGE
    assert "No benchmark note has the id dev-999." in capsys.readouterr().err
    assert cli.main(["plan", "--note", "x", "--answer", "no separator"]) == cli.EXIT_USAGE
    assert "QUESTION=ANSWER" in capsys.readouterr().err
    assert cli.main(["plan", "--note", " "]) == cli.EXIT_USAGE
    assert "VALIDATION_FAILED" in capsys.readouterr().err
