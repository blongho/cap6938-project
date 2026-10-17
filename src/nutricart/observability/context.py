# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Correlation identifiers carried implicitly through a request or a planning run.

Context variables follow the request across threads and tasks, so log lines and spans can
be tied to one request or run without threading identifiers through every signature.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

_request_id: ContextVar[str | None] = ContextVar("nutricart_request_id", default=None)
_run_id: ContextVar[str | None] = ContextVar("nutricart_run_id", default=None)


def current_request_id() -> str | None:
    """The request being served, if any."""
    return _request_id.get()


def current_run_id() -> str | None:
    """The planning or evaluation run in progress, if any."""
    return _run_id.get()


@contextmanager
def request_scope(request_id: str) -> Iterator[None]:
    """Bind a request id for the duration of the block."""
    token = _request_id.set(request_id)
    try:
        yield
    finally:
        _request_id.reset(token)


@contextmanager
def run_scope(run_id: str) -> Iterator[None]:
    """Bind a run id for the duration of the block."""
    token = _run_id.set(run_id)
    try:
        yield
    finally:
        _run_id.reset(token)
