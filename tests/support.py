# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Test doubles shared across suites."""


class FakeClock:
    """Monotonic time that only moves when a test (or an injected sleep) moves it."""

    def __init__(self, start: float = 1_000.0) -> None:
        self.now = start
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class MemoryCacheStore:
    """A dict-backed cache store for middleware tests."""

    def __init__(self) -> None:
        self.entries: dict[tuple[str, str], str] = {}

    def get(self, namespace: str, key: str) -> str | None:
        return self.entries.get((namespace, key))

    def put(self, namespace: str, key: str, value: str) -> None:
        self.entries[(namespace, key)] = value
