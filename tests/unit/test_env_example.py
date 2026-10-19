# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""`.env.example` is the configuration reference: it must list every variable, document each
one's default and production value, and agree with `config/base.yaml`."""

import json
import re
from pathlib import Path
from typing import Any, get_args

import pytest
import yaml

from nutricart.config import (
    ENV_NESTED_DELIMITER,
    ENV_PREFIX,
    ROOT_ENV_VAR,
    SecretName,
    env_var_names,
)

SECRETS = frozenset(get_args(SecretName))
_VARIABLE = re.compile(r"^#?\s*([A-Z][A-Z0-9_]*)=(.*)$")


def _documented(project_root: Path) -> dict[str, tuple[str, str]]:
    """Variable name to (example value, the comment block above it)."""
    found: dict[str, tuple[str, str]] = {}
    comments: list[str] = []
    for line in (project_root / ".env.example").read_text(encoding="utf-8").splitlines():
        match = _VARIABLE.match(line)
        if match:
            found[match.group(1)] = (match.group(2), " ".join(comments))
            comments = []
        elif line.startswith("#"):
            comments.append(line.lstrip("# "))
        else:
            comments = []
    return found


def _as_env(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, dict)):
        return json.dumps(value)
    return str(value)


def _default(base: dict[str, Any], name: str) -> Any:
    node: Any = base
    for part in name.removeprefix(ENV_PREFIX).lower().split(ENV_NESTED_DELIMITER):
        node = node[part]
    return node


def test_every_variable_is_documented_and_nothing_else(project_root: Path) -> None:
    assert set(_documented(project_root)) == set(env_var_names())


@pytest.mark.parametrize("name", env_var_names())
def test_each_variable_states_default_and_production(project_root: Path, name: str) -> None:
    _, comment = _documented(project_root)[name]
    assert "Default:" in comment
    assert "Production:" in comment


@pytest.mark.parametrize("name", sorted(set(env_var_names()) - SECRETS - {ROOT_ENV_VAR}))
def test_documented_defaults_match_base_yaml(project_root: Path, name: str) -> None:
    base = yaml.safe_load((project_root / "config" / "base.yaml").read_text(encoding="utf-8"))
    example, comment = _documented(project_root)[name]
    expected = _as_env(_default(base, name))
    assert example == expected
    assert f"Default: {expected}." in comment


@pytest.mark.parametrize("name", sorted(SECRETS))
def test_secrets_ship_empty(project_root: Path, name: str) -> None:
    assert _documented(project_root)[name][0] == ""
