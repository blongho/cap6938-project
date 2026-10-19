# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Shared fixtures. Every test runs with no NUTRICART_* variables and no real keys."""

import os
import shutil
from pathlib import Path
from typing import get_args

import pytest
from hypothesis import settings as hypothesis_settings

from nutricart.config import ENV_PREFIX, SecretName, Settings, load_settings
from tests.support import FakeClock, MemoryCacheStore

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SECRET_VARS = frozenset(get_args(SecretName))

# Derandomized so a property test fails the same way on every machine and in CI.
hypothesis_settings.register_profile("nutricart", derandomize=True, deadline=None)
hypothesis_settings.load_profile("nutricart")


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in list(os.environ):
        if name.upper().startswith(ENV_PREFIX) or name.upper() in SECRET_VARS:
            monkeypatch.delenv(name)


@pytest.fixture
def project_root() -> Path:
    return PROJECT_ROOT


@pytest.fixture
def config_root(tmp_path: Path) -> Path:
    """A throwaway project root holding a copy of the real configuration."""
    shutil.copytree(PROJECT_ROOT / "config", tmp_path / "config")
    shutil.copytree(PROJECT_ROOT / "data" / "kg", tmp_path / "data" / "kg")
    shutil.copytree(PROJECT_ROOT / "data" / "recipes", tmp_path / "data" / "recipes")
    return tmp_path


@pytest.fixture
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    """Real defaults, with runtime state redirected into the test's temporary directory."""
    monkeypatch.setenv("NUTRICART_PATHS__TRACES_DIR", str(tmp_path / "traces"))
    monkeypatch.setenv("NUTRICART_PATHS__CACHE_DB", str(tmp_path / "cache" / "responses.sqlite3"))
    return load_settings(root=PROJECT_ROOT, use_env_file=False)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def memory_store() -> MemoryCacheStore:
    return MemoryCacheStore()
