# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Generated artifacts must match their sources, and regenerating must pick up KG edits."""

import shutil
from pathlib import Path

import pytest
from pydantic import ValidationError

from nutricart import codegen
from nutricart.domain.kg_schema import AllergenCatalog


@pytest.mark.parametrize("relative", list(codegen.targets(Path())), ids=str)
def test_committed_artifact_matches_its_source(project_root: Path, relative: Path) -> None:
    render = codegen.targets(project_root)[relative]
    committed = (project_root / relative).read_text(encoding="utf-8")
    assert committed == render(), f"{relative} is stale: run `uv run nox -s codegen`"


@pytest.mark.parametrize("relative", list(codegen.directory_targets(Path())), ids=str)
def test_committed_directory_matches_its_source(project_root: Path, relative: Path) -> None:
    render = codegen.directory_targets(project_root)[relative]
    committed = codegen.read_directory(project_root / relative)
    assert committed == render(), f"{relative} is stale: run `uv run nox -s codegen`"


def test_writing_a_directory_removes_files_its_source_dropped(config_root: Path) -> None:
    project = Path(__file__).resolve().parents[2]
    shutil.copytree(project / "data" / "fixtures", config_root / "data" / "fixtures")
    shutil.copytree(project / "data" / "nutrition", config_root / "data" / "nutrition")
    shutil.copytree(project / "data" / "commerce", config_root / "data" / "commerce")
    for relative in codegen.targets(config_root):
        (config_root / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(project / relative, config_root / relative)
    stray = config_root / codegen.COMMERCE_FIXTURES_PATH / f"{'f' * 64}.json"
    stray.write_text("{}", encoding="utf-8")

    assert codegen.main(["--check", "--root", str(config_root)]) == 1
    assert codegen.main(["--root", str(config_root)]) == 0
    assert not stray.exists()
    assert codegen.main(["--check", "--root", str(config_root)]) == 0


def test_check_mode_passes_on_the_committed_tree(project_root: Path) -> None:
    assert codegen.main(["--check", "--root", str(project_root)]) == 0


def test_adding_an_allergen_regenerates_the_vocabulary(config_root: Path) -> None:
    project = Path(__file__).resolve().parents[2]
    for relative in codegen.targets(config_root):
        (config_root / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(project / relative, config_root / relative)
    # The nutrient table is rebuilt by replaying the recorded FoodData Central responses.
    shutil.copytree(project / "data" / "fixtures", config_root / "data" / "fixtures")
    shutil.copy(
        project / "data" / "nutrition" / "overrides.yaml",
        config_root / "data" / "nutrition" / "overrides.yaml",
    )
    shutil.copytree(project / "data" / "commerce", config_root / "data" / "commerce")
    allergens = config_root / "data" / "kg" / "allergens.yaml"
    mustard = "  - id: mustard\n    label: Mustard\n    reference: EU Regulation 1169/2011\n"
    text = allergens.read_text(encoding="utf-8")
    allergens.write_text(text.replace("allergens:\n", f"allergens:\n{mustard}"), encoding="utf-8")

    assert codegen.main(["--check", "--root", str(config_root)]) == 1
    assert codegen.main(["--root", str(config_root)]) == 0
    assert '"mustard"' in (config_root / codegen.VOCABULARY_PATH).read_text(encoding="utf-8")
    assert codegen.main(["--check", "--root", str(config_root)]) == 0


def test_duplicate_kg_ids_are_rejected() -> None:
    entry = {"id": "milk", "label": "Milk", "reference": "FALCPA"}
    with pytest.raises(ValidationError, match="duplicate allergen ids: milk"):
        AllergenCatalog.model_validate({"allergens": [entry, entry]})
