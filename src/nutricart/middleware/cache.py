# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Response cache: sits before rate limiting and retry, so a hit costs nothing.

In ``read_only`` (offline) mode a miss raises :class:`CacheMiss` instead of reaching the
network, which is what makes the offline guarantee enforceable rather than hoped for.

Two stores exist. The local SQLite cache is gitignored runtime state. The fixture store is
committed: one JSON file per response, so a review shows exactly what offline mode replays.
"""

import json
import logging
import re
import sqlite3
from collections.abc import Callable, Sequence
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, Protocol

from opentelemetry import trace
from pydantic import BaseModel, ValidationError

from nutricart.domain.errors import CacheMiss
from nutricart.domain.models import CachePolicy
from nutricart.middleware.base import Call
from nutricart.observability import semconv

_log = logging.getLogger(__name__)

_SCHEMA: Final = """
CREATE TABLE IF NOT EXISTS responses (
    namespace  TEXT NOT NULL CHECK (length(namespace) > 0),
    key        TEXT NOT NULL CHECK (length(key) > 0),
    value      TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (namespace, key)
)
"""


class CacheStore(Protocol):
    """Where cached responses live: SQLite locally, committed fixtures later."""

    def get(self, namespace: str, key: str) -> str | None:
        """Return the stored JSON, or ``None`` on a miss."""
        ...

    def put(self, namespace: str, key: str, value: str) -> None:
        """Store JSON, replacing any previous value for the key."""
        ...


class SqliteCacheStore:
    """A SQLite-backed store; one short-lived connection per operation, so it is thread-safe."""

    def __init__(self, path: Path, *, busy_timeout_s: float) -> None:
        """Create the store. The file is only created by the first write.

        Args:
            path: The database file.
            busy_timeout_s: How long a writer waits for a concurrent writer.
        """
        self._path = path
        self._busy_timeout_s = busy_timeout_s

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self._path, timeout=self._busy_timeout_s)
        connection.execute(_SCHEMA)
        return connection

    def get(self, namespace: str, key: str) -> str | None:
        """Return the stored JSON, or ``None`` when absent (including no database yet)."""
        if not self._path.is_file():
            return None
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT value FROM responses WHERE namespace = ? AND key = ?", (namespace, key)
            ).fetchone()
        return None if row is None else str(row[0])

    def put(self, namespace: str, key: str, value: str) -> None:
        """Insert or replace one entry atomically."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection, connection:
            connection.execute(
                "INSERT OR REPLACE INTO responses (namespace, key, value, created_at) "
                "VALUES (?, ?, ?, ?)",
                (namespace, key, value, datetime.now(UTC).isoformat()),
            )


_SAFE_NAMESPACE: Final = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*$")
_SAFE_KEY: Final = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


class FixtureStore:
    """Committed responses under ``<root>/<namespace>/<key>.json``.

    Namespaces and keys are checked against strict patterns before they become paths, so no
    key can name a file outside the fixture directory.
    """

    def __init__(self, root: Path) -> None:
        """Create the store. Directories are created by the first write."""
        self._root = root

    def _path(self, namespace: str, key: str) -> Path:
        if not _SAFE_NAMESPACE.match(namespace) or not _SAFE_KEY.match(key):
            raise ValueError("fixture namespace or key has an unsafe form")
        return self._root / namespace / f"{key}.json"

    def get(self, namespace: str, key: str) -> str | None:
        """Return the stored response JSON, or ``None`` when there is no fixture."""
        path = self._path(namespace, key)
        if not path.is_file():
            return None
        entry = json.loads(path.read_text(encoding="utf-8"))
        return json.dumps(entry["response"], ensure_ascii=False)

    def put(self, namespace: str, key: str, value: str) -> None:
        """Write one fixture as stable, reviewable JSON."""
        path = self._path(namespace, key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            fixture_entry(namespace, key, value, recorded_at=datetime.now(UTC)),
            encoding="utf-8",
            newline="\n",
        )


def fixture_entry(namespace: str, key: str, value: str, *, recorded_at: datetime) -> str:
    """The text of one fixture file: the response with what it answers and when it was made."""
    entry = {
        "namespace": namespace,
        "request_sha256": key,
        "recorded_at": recorded_at.isoformat(timespec="seconds"),
        "response": json.loads(value),
    }
    return json.dumps(entry, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


class TieredStore:
    """Reads from several stores in order and writes to one."""

    def __init__(self, readers: Sequence[CacheStore], writer: CacheStore) -> None:
        """Create the store.

        Args:
            readers: Consulted in order; the first hit wins.
            writer: Receives every new entry.
        """
        self._readers = tuple(readers)
        self._writer = writer

    def get(self, namespace: str, key: str) -> str | None:
        """Return the first stored value."""
        for reader in self._readers:
            if (value := reader.get(namespace, key)) is not None:
                return value
        return None

    def put(self, namespace: str, key: str, value: str) -> None:
        """Store in the writer."""
        self._writer.put(namespace, key, value)


class Cache:
    """Serves hits, stores misses (``read_write``) or refuses misses (``read_only``)."""

    def __init__(self, store: CacheStore, policy: CachePolicy) -> None:
        """Create the layer."""
        self._store = store
        self._policy = policy

    def __call__[ResultT: BaseModel](
        self, call: Call[ResultT], proceed: Callable[[], ResultT], /
    ) -> ResultT:
        """Answer from the cache when the policy and the call allow it."""
        if self._policy == "off" or call.cache_key is None:
            return proceed()
        span = trace.get_current_span()
        namespace = call.namespace
        stored = self._store.get(namespace, call.cache_key)
        if stored is not None:
            try:
                result = call.result_type.model_validate_json(stored)
            except ValidationError:
                _log.warning("cache.entry_invalid", extra={"fields": {"namespace": namespace}})
            else:
                span.set_attribute(semconv.CACHE_HIT, True)
                return result
        span.set_attribute(semconv.CACHE_HIT, False)
        if self._policy == "read_only":
            raise CacheMiss(call.service)
        result = proceed()
        self._store.put(namespace, call.cache_key, result.model_dump_json())
        return result
