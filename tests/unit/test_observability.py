# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
import json
import logging
import sys
from pathlib import Path

import pytest
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.trace import Status, StatusCode, format_trace_id
from pydantic import JsonValue

from nutricart.determinism import derive_rng, derive_seed
from nutricart.observability import semconv
from nutricart.observability.context import (
    current_request_id,
    request_scope,
    run_scope,
    step_listener,
    step_started,
)
from nutricart.observability.logging import JsonFormatter, configure_logging
from nutricart.observability.redaction import PLACEHOLDER, Redactor
from nutricart.observability.tracing import (
    JsonlSpanExporter,
    RecentTraces,
    create_tracer_provider,
)

LEAKY_KEY = "gsk_abcdefghijklmnopqrstuvwxyz012345"


class TestRedactor:
    @pytest.mark.parametrize(
        ("text", "leaked"),
        [
            (f"upstream said key {LEAKY_KEY}", LEAKY_KEY),
            ("Authorization: Bearer abc.def-123", "abc.def-123"),
            ("GET /foods?api_key=fdc-123456&query=whey", "fdc-123456"),
            ('{"password": "hunter22"}', "hunter22"),
            ("exact configured value s3cr3t-value here", "s3cr3t-value"),
        ],
    )
    def test_removes_secrets(self, text: str, leaked: str) -> None:
        redacted = Redactor(["s3cr3t-value"]).redact(text)
        assert leaked not in redacted
        assert PLACEHOLDER in redacted

    def test_walks_nested_values_and_keeps_shape(self) -> None:
        value: dict[str, JsonValue] = {
            "outer": [{"inner": "s3cr3t-value"}, 3, None],
            "s3cr3t-value": True,
        }
        assert Redactor(["s3cr3t-value"]).redact_mapping(value) == {
            "outer": [{"inner": PLACEHOLDER}, 3, None],
            PLACEHOLDER: True,
        }

    def test_ignores_values_too_short_to_be_secrets(self) -> None:
        assert Redactor(["ab"]).redact("table cab") == "table cab"


class TestJsonLogging:
    def record(self, message: str, **fields: object) -> logging.LogRecord:
        record = logging.LogRecord("nutricart.test", logging.INFO, __file__, 1, message, None, None)
        record.fields = fields
        return record

    def test_lines_are_json_with_correlation_and_redaction(self) -> None:
        formatter = JsonFormatter(redactor=Redactor([LEAKY_KEY]), static_fields={"service": "api"})
        with request_scope("req-12345678"), run_scope("run-1"):
            line = formatter.format(
                self.record(f"called with {LEAKY_KEY}", note_sha256="ab", level="x")
            )
        payload = json.loads(line)
        assert payload["request_id"] == "req-12345678"
        assert payload["run_id"] == "run-1"
        assert payload["service"] == "api"
        assert payload["note_sha256"] == "ab"
        assert payload["level"] == "INFO"  # structured fields cannot overwrite core keys
        assert LEAKY_KEY not in line
        assert payload["ts"].endswith("+00:00")

    def test_exceptions_are_recorded_by_type(self) -> None:
        formatter = JsonFormatter(redactor=Redactor(), static_fields={})
        try:
            raise RuntimeError(f"boom {LEAKY_KEY}")
        except RuntimeError:
            record = logging.LogRecord(
                "t", logging.ERROR, __file__, 1, "failed", None, sys.exc_info()
            )
        payload = json.loads(formatter.format(record))
        assert payload["exc_type"] == "RuntimeError"
        assert LEAKY_KEY not in payload["exc"]

    def test_configure_is_idempotent(self) -> None:
        root = logging.getLogger()
        before = len(root.handlers)
        for _ in range(3):
            configure_logging("INFO", redactor=Redactor(), static_fields={})
        assert len(root.handlers) == before + 1
        configure_logging("WARNING", redactor=Redactor(), static_fields={})
        assert root.level == logging.WARNING

    def test_request_scope_resets(self) -> None:
        with request_scope("req-abcdefgh"):
            assert current_request_id() == "req-abcdefgh"
        assert current_request_id() is None


class TestTracing:
    def test_spans_become_trace_records(self, tmp_path: Path) -> None:
        provider = create_tracer_provider(tmp_path, Redactor([LEAKY_KEY]))
        tracer = provider.get_tracer("test")
        with tracer.start_as_current_span("llm.complete") as span:
            span.set_attribute(semconv.RUN_ID, "run-9")
            span.set_attribute(semconv.TOKENS_IN, 120)
            span.set_attribute(semconv.TOKENS_OUT, 40)
            span.set_attribute(semconv.COST_USD, "0.000123")
            span.set_attribute(semconv.ATTEMPT, 2)
            span.set_attribute("upstream.message", f"echoed {LEAKY_KEY}")
            span.add_event(semconv.EVENT_RETRY, {"attempt": 1})
            span.set_status(Status(StatusCode.OK))
        provider.shutdown()

        [trace_file] = tmp_path.glob("*.jsonl")
        record = json.loads(trace_file.read_text(encoding="utf-8"))
        assert record["step"] == "llm.complete"
        assert record["run_id"] == "run-9"
        assert (record["tokens_in"], record["tokens_out"], record["cost_usd"]) == (
            120,
            40,
            "0.000123",
        )
        assert record["attempt"] == 2
        assert record["status"] == "ok"
        assert record["events"][0]["name"] == "retry"
        assert record["started_at"].endswith("+00:00")
        assert len(record["trace_id"]) == 32
        assert LEAKY_KEY not in trace_file.read_text(encoding="utf-8")

    def test_export_failure_is_reported_not_raised(self, tmp_path: Path) -> None:
        exporter = JsonlSpanExporter(tmp_path, Redactor())  # a directory cannot be appended to
        assert exporter.export([ReadableSpan(name="x")]).name == "FAILURE"


def test_seeds_are_stable_and_independent() -> None:
    assert derive_seed(20261017, "retry.llm") == derive_seed(20261017, "retry.llm")
    assert derive_seed(20261017, "retry.llm") != derive_seed(20261017, "faults.llm")
    # Pinned: SHA-256 based, so the value is identical on every platform and Python build.
    assert derive_seed(20261017, "retry.llm") == 7003130968677592256
    assert derive_rng(5, "a").random() == derive_rng(5, "a").random()


class TestRecentTraces:
    @staticmethod
    def provider(keep: int) -> tuple[TracerProvider, RecentTraces]:
        recent = RecentTraces(Redactor(("s3cret-value",)), max_traces=keep)
        provider = TracerProvider()
        provider.add_span_processor(recent)
        return provider, recent

    def test_keeps_each_runs_spans_under_its_trace_redacted(self) -> None:
        provider, recent = self.provider(keep=2)
        tracer = provider.get_tracer("test")
        with (
            tracer.start_as_current_span("run") as root,
            tracer.start_as_current_span("step.parse") as step,
        ):
            step.set_attribute("detail", "key s3cret-value")
        trace_id = format_trace_id(root.get_span_context().trace_id)
        first, second = recent.spans(trace_id)
        assert (first["step"], second["step"]) == ("step.parse", "run")
        assert "s3cret-value" not in json.dumps(first)

    def test_only_the_newest_traces_are_kept(self) -> None:
        provider, recent = self.provider(keep=2)
        tracer = provider.get_tracer("test")
        ids = []
        for _ in range(3):
            with tracer.start_as_current_span("run") as span:
                ids.append(format_trace_id(span.get_span_context().trace_id))
        assert recent.spans(ids[0]) == ()
        assert len(recent.spans(ids[2])) == 1

    def test_zero_keeps_nothing(self) -> None:
        provider, recent = self.provider(keep=0)
        with provider.get_tracer("test").start_as_current_span("run") as span:
            trace_id = format_trace_id(span.get_span_context().trace_id)
        assert recent.spans(trace_id) == ()


def test_a_step_listener_hears_steps_only_inside_its_block() -> None:
    heard: list[str] = []
    step_started("before")
    with step_listener(heard.append):
        step_started("parse")
        step_started("list")
    step_started("after")
    assert heard == ["parse", "list"]
