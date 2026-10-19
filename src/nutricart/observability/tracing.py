# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""OpenTelemetry tracer setup and the JSONL exporter.

Each span becomes one JSON line with the fields the evaluation reports on: run id, step,
UTC start time, duration, tokens, cost, status, error code and attempt count. The provider
is returned rather than installed globally, so tests and multiple apps never fight over
OpenTelemetry's process-wide singleton.
"""

import json
import threading
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.trace import format_span_id, format_trace_id
from pydantic import JsonValue

from nutricart import __version__
from nutricart.observability import semconv
from nutricart.observability.redaction import Redactor

_PROMOTED: Final = (
    semconv.RUN_ID,
    semconv.TOKENS_IN,
    semconv.TOKENS_OUT,
    semconv.COST_USD,
    semconv.ERROR_CODE,
    semconv.ATTEMPT,
)


def _iso(nanoseconds: int) -> str:
    return datetime.fromtimestamp(nanoseconds / 1e9, UTC).isoformat(timespec="microseconds")


def _json(value: object) -> JsonValue:
    if value is None or isinstance(value, str | bool | int | float):
        return value
    if isinstance(value, Mapping):
        return {str(key): _json(item) for key, item in value.items()}
    if isinstance(value, Sequence):
        return [_json(item) for item in value]
    return str(value)


def span_record(span: ReadableSpan, redactor: Redactor) -> dict[str, JsonValue]:
    """Flatten one finished span into the trace-record shape."""
    attributes = {key: _json(value) for key, value in (span.attributes or {}).items()}
    promoted = {key: attributes.pop(key, None) for key in _PROMOTED}
    context = span.get_span_context()
    start = span.start_time or 0
    end = span.end_time or start
    record: dict[str, JsonValue] = {
        "run_id": promoted[semconv.RUN_ID],
        "trace_id": format_trace_id(context.trace_id) if context else None,
        "span_id": format_span_id(context.span_id) if context else None,
        "parent_span_id": format_span_id(span.parent.span_id) if span.parent else None,
        "step": span.name,
        "started_at": _iso(start),
        "duration_ms": round((end - start) / 1e6, 3),
        "tokens_in": promoted[semconv.TOKENS_IN],
        "tokens_out": promoted[semconv.TOKENS_OUT],
        "cost_usd": promoted[semconv.COST_USD],
        "status": span.status.status_code.name.lower(),
        "error_code": promoted[semconv.ERROR_CODE],
        "attempt": promoted[semconv.ATTEMPT],
        "attributes": attributes,
        "events": [
            {
                "name": event.name,
                "at": _iso(event.timestamp),
                "attributes": {k: _json(v) for k, v in (event.attributes or {}).items()},
            }
            for event in span.events
        ],
    }
    return redactor.redact_mapping(record)


class JsonlSpanExporter(SpanExporter):
    """Appends one UTF-8 JSON line per span to a file, safely across threads."""

    def __init__(self, path: Path, redactor: Redactor) -> None:
        """Create the exporter; the parent directory is created on first export."""
        self._path = path
        self._redactor = redactor
        self._lock = threading.Lock()

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        """Write the spans; a write failure is reported, never raised into the caller."""
        lines = "".join(
            json.dumps(span_record(span, self._redactor), ensure_ascii=False, sort_keys=True) + "\n"
            for span in spans
        )
        try:
            with self._lock:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                with self._path.open("a", encoding="utf-8", newline="\n") as handle:
                    handle.write(lines)
        except OSError:
            return SpanExportResult.FAILURE
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        """Nothing to release: the file is opened per export."""

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        """Spans are written synchronously, so there is never anything pending."""
        return True


class RecentTraces(SpanProcessor):
    """Keeps the span records of the latest runs in memory, for a trace panel to show.

    Records are the redacted shape the JSONL exporter writes. Only the newest
    ``max_traces`` traces are kept, so memory stays bounded however long the process runs.
    """

    def __init__(self, redactor: Redactor, *, max_traces: int) -> None:
        """Create the processor."""
        self._redactor = redactor
        self._max_traces = max_traces
        self._lock = threading.Lock()
        self._traces: OrderedDict[str, list[dict[str, JsonValue]]] = OrderedDict()

    def on_end(self, span: ReadableSpan) -> None:
        """Keep the finished span's record under its trace."""
        if self._max_traces == 0:
            return
        record = span_record(span, self._redactor)
        trace_id = record["trace_id"]
        if not isinstance(trace_id, str):
            return
        with self._lock:
            self._traces.setdefault(trace_id, []).append(record)
            self._traces.move_to_end(trace_id)
            while len(self._traces) > self._max_traces:
                self._traces.popitem(last=False)

    def spans(self, trace_id: str) -> tuple[dict[str, JsonValue], ...]:
        """The records of one trace in the order the spans ended, or none if it dropped out."""
        with self._lock:
            return tuple(self._traces.get(trace_id, ()))


def create_tracer_provider(traces_dir: Path, redactor: Redactor) -> TracerProvider:
    """Build a provider that writes spans to ``<traces_dir>/<UTC date>.jsonl``.

    Spans are exported synchronously so a trace is complete the moment a run returns,
    which the demo's trace panel and the evaluation harness both rely on.
    """
    provider = TracerProvider(
        resource=Resource.create({"service.name": "nutricart", "service.version": __version__}),
        shutdown_on_exit=False,
    )
    path = traces_dir / f"{datetime.now(UTC):%Y-%m-%d}.jsonl"
    provider.add_span_processor(SimpleSpanProcessor(JsonlSpanExporter(path, redactor)))
    return provider
