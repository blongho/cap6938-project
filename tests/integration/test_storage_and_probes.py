# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Adapters to the filesystem: the SQLite cache store, readiness checks and the health probe."""

import threading
import urllib.error
import urllib.request
from pathlib import Path
from types import TracebackType
from typing import Self

import pytest

from nutricart.config import Settings
from nutricart.interfaces.api import healthcheck
from nutricart.interfaces.ui import healthcheck as ui_healthcheck
from nutricart.middleware.cache import SqliteCacheStore
from nutricart.service import NutriCartService


class TestSqliteCacheStore:
    def test_reading_never_creates_the_database(self, tmp_path: Path) -> None:
        path = tmp_path / "cache" / "responses.sqlite3"
        assert SqliteCacheStore(path, busy_timeout_s=1.0).get("llm.complete", "k") is None
        assert not path.exists()

    def test_round_trip_replace_and_namespaces(self, tmp_path: Path) -> None:
        store = SqliteCacheStore(tmp_path / "cache" / "responses.sqlite3", busy_timeout_s=1.0)
        store.put("llm.complete", "k", '{"v": 1}')
        store.put("llm.complete", "k", '{"v": 2}')
        store.put("nutrients.search", "k", '{"v": 3}')
        assert store.get("llm.complete", "k") == '{"v": 2}'
        assert store.get("nutrients.search", "k") == '{"v": 3}'
        assert store.get("commerce.match_products", "k") is None

    def test_concurrent_writers(self, tmp_path: Path) -> None:
        store = SqliteCacheStore(tmp_path / "responses.sqlite3", busy_timeout_s=5.0)
        threads = [
            threading.Thread(target=store.put, args=("llm.complete", f"k{i}", f'"{i}"'))
            for i in range(20)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert all(store.get("llm.complete", f"k{i}") == f'"{i}"' for i in range(20))


class TestReadiness:
    def test_ready_with_defaults(self, settings: Settings) -> None:
        assert NutriCartService(settings).readiness().ready

    def test_unwritable_trace_storage_is_not_ready(
        self, settings: Settings, tmp_path: Path
    ) -> None:
        blocker = tmp_path / "file-not-dir"
        blocker.write_text("x", encoding="utf-8")
        broken = settings.model_copy(
            update={"paths": settings.paths.model_copy(update={"traces_dir": blocker / "traces"})}
        )
        checks = {check.name: check.ok for check in NutriCartService(broken).readiness().checks}
        assert checks == {"kg_data": True, "trace_storage": False}

    def test_trace_storage_is_not_checked_when_tracing_is_off(self, settings: Settings) -> None:
        off = settings.model_copy(
            update={"tracing": settings.tracing.model_copy(update={"enabled": False})}
        )
        assert [check.name for check in NutriCartService(off).readiness().checks] == ["kg_data"]


class FakeResponse:
    def __init__(self, status: int) -> None:
        self.status = status

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        return None


class TestHealthcheck:
    def test_probes_loopback_when_bound_to_all_interfaces(
        self, monkeypatch: pytest.MonkeyPatch, config_root: Path
    ) -> None:
        seen: list[str] = []

        def fake_urlopen(url: str, timeout: float) -> FakeResponse:
            seen.append(url)
            return FakeResponse(200)

        monkeypatch.chdir(config_root)
        monkeypatch.setenv("NUTRICART_API__HOST", "0.0.0.0")  # noqa: S104 - the case under test
        monkeypatch.setenv("NUTRICART_API__PORT", "8123")
        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
        assert healthcheck.main() == 0
        assert seen == ["http://127.0.0.1:8123/v1/health"]

    def test_unreachable_server_is_unhealthy(
        self, monkeypatch: pytest.MonkeyPatch, config_root: Path
    ) -> None:
        def refuse(url: str, timeout: float) -> FakeResponse:
            raise urllib.error.URLError("connection refused")

        monkeypatch.chdir(config_root)
        monkeypatch.setattr(urllib.request, "urlopen", refuse)
        assert healthcheck.main() == 1

    def test_the_demo_is_probed_on_streamlits_health_path(
        self, monkeypatch: pytest.MonkeyPatch, config_root: Path
    ) -> None:
        seen: list[str] = []

        def fake_urlopen(url: str, timeout: float) -> FakeResponse:
            seen.append(url)
            return FakeResponse(200)

        monkeypatch.chdir(config_root)
        monkeypatch.setenv("NUTRICART_UI__HOST", "0.0.0.0")  # noqa: S104 - the case under test
        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
        assert ui_healthcheck.main() == 0
        assert seen == ["http://127.0.0.1:8501/_stcore/health"]
