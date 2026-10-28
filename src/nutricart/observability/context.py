# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Correlation identifiers carried implicitly through a request or a planning run.

Context variables follow the request across threads and tasks, so log lines and spans can
be tied to one request or run without threading identifiers through every signature.
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar

_request_id: ContextVar[str | None] = ContextVar("nutricart_request_id", default=None)
_run_id: ContextVar[str | None] = ContextVar("nutricart_run_id", default=None)
_on_step: ContextVar[Callable[[str], None] | None] = ContextVar("nutricart_on_step", default=None)
_attempt: ContextVar[int] = ContextVar("nutricart_attempt", default=1)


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


def current_attempt() -> int:
    """Which attempt at the same work this is, for pass^k; 1 outside an evaluation."""
    return _attempt.get()


@contextmanager
def attempt_scope(attempt: int) -> Iterator[None]:
    """Bind an attempt number for the duration of the block."""
    token = _attempt.set(attempt)
    try:
        yield
    finally:
        _attempt.reset(token)


def step_started(step: str) -> None:
    """Tell whoever listens to this run that a pipeline step has started."""
    if (listener := _on_step.get()) is not None:
        listener(step)


@contextmanager
def step_listener(listener: Callable[[str], None]) -> Iterator[None]:
    """Call ``listener`` with each step's name as it starts, for the duration of the block.

    A page shows progress with it while a plan runs. The listener must be quick and must not
    raise: it runs inside the pipeline.
    """
    token = _on_step.set(listener)
    try:
        yield
    finally:
        _on_step.reset(token)
