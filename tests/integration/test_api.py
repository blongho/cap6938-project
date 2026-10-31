# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The HTTP contract: envelopes, status codes, request ids, headers and limits."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import Response

from nutricart import __version__
from nutricart.benchmark import load_notes
from nutricart.config import Settings, load_settings
from nutricart.domain.errors import ConfigError, ErrorCode, InfeasiblePlan
from nutricart.interfaces.api.app import create_app
from nutricart.interfaces.api.errors import HTTP_STATUS
from tests.conftest import PROJECT_ROOT
from tests.support import FakeClock

ERROR_KEYS = {"success", "message", "code", "errors", "request_id"}
SUCCESS_KEYS = {"success", "message", "data", "meta", "request_id"}


def api_settings(settings: Settings, **changes: object) -> Settings:
    return settings.model_copy(update={"api": settings.api.model_copy(update=changes)})


@pytest.fixture
def app(settings: Settings, clock: FakeClock) -> FastAPI:
    app = create_app(settings, clock=clock)

    @app.get("/test/crash")
    def crash() -> None:
        raise RuntimeError("database password is hunter2 at /srv/secret/path")

    @app.get("/test/config")
    def config() -> None:
        raise ConfigError("internal detail: /etc/nutricart")

    @app.get("/test/infeasible")
    def infeasible() -> None:
        raise InfeasiblePlan("Dinner on day 3 is 14% under the energy target.")

    @app.get("/test/typed")
    def typed(count: int) -> int:
        return count

    return app


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client


def assert_error(response: Response, status: int, code: ErrorCode) -> dict[str, Any]:
    assert response.status_code == status
    body: dict[str, Any] = response.json()
    assert set(body) == ERROR_KEYS
    assert body["success"] is False
    assert body["code"] == code.value
    assert body["request_id"] == response.headers["X-Request-ID"]
    return body


def test_every_code_has_an_http_status() -> None:
    assert set(HTTP_STATUS) == set(ErrorCode)


def test_health_uses_the_success_envelope(client: TestClient) -> None:
    response = client.get("/v1/health")
    body = response.json()
    assert response.status_code == 200
    assert set(body) == SUCCESS_KEYS
    assert body["success"] is True
    assert body["data"] == {"status": "alive", "version": __version__}
    assert body["request_id"] == response.headers["X-Request-ID"]


def test_index_points_to_everything_else(client: TestClient) -> None:
    response = client.get("/")
    body = response.json()
    assert response.status_code == 200
    assert set(body) == SUCCESS_KEYS
    assert body["data"]["version"] == __version__
    links = body["data"]["links"]
    assert links == {
        "health": "/v1/health",
        "ready": "/v1/ready",
        "openapi": "/v1/openapi.json",
        "docs": "/docs",
    }
    assert all(client.get(path).status_code == 200 for path in links.values())


def test_index_omits_docs_when_they_are_disabled(settings: Settings, clock: FakeClock) -> None:
    with TestClient(create_app(api_settings(settings, docs_enabled=False), clock=clock)) as client:
        links = client.get("/").json()["data"]["links"]
    assert "docs" not in links


def test_security_headers_on_every_response(client: TestClient) -> None:
    for path in ("/v1/health", "/missing"):
        headers = client.get(path).headers
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert headers["X-Frame-Options"] == "DENY"
        assert headers["Content-Security-Policy"] == "default-src 'none'; frame-ancestors 'none'"
        assert headers["Cache-Control"] == "no-store"
        assert "server" not in headers


def test_docs_page_gets_the_relaxed_policy_it_needs(client: TestClient) -> None:
    response = client.get("/docs")
    assert response.status_code == 200
    assert "cdn.jsdelivr.net" in response.headers["Content-Security-Policy"]


def test_docs_can_be_disabled(settings: Settings, clock: FakeClock) -> None:
    with TestClient(create_app(api_settings(settings, docs_enabled=False), clock=clock)) as client:
        assert client.get("/docs").status_code == 404
        assert client.get("/v1/openapi.json").json()["openapi"].startswith("3.1")


@pytest.mark.parametrize(
    ("sent", "echoed"),
    [("trace-abc-12345678", True), ("bad id with spaces", False), ("short", False)],
)
def test_request_id_is_echoed_only_when_well_formed(
    client: TestClient, sent: str, echoed: bool
) -> None:
    response = client.get("/v1/health", headers={"X-Request-ID": sent})
    assert (response.headers["X-Request-ID"] == sent) is echoed
    assert response.json()["request_id"] == response.headers["X-Request-ID"]


def test_ready_when_dependencies_are_in_place(client: TestClient) -> None:
    body = client.get("/v1/ready").json()
    assert body["success"] is True
    assert {check["name"] for check in body["data"]["checks"]} == {"kg_data", "trace_storage"}


def test_not_ready_names_the_failing_check_without_paths(
    settings: Settings, clock: FakeClock, tmp_path: Path
) -> None:
    missing = settings.model_copy(
        update={"paths": settings.paths.model_copy(update={"kg_dir": tmp_path / "absent"})}
    )
    with TestClient(create_app(missing, clock=clock)) as client:
        response = client.get("/v1/ready")
    body = assert_error(response, 503, ErrorCode.NOT_READY)
    assert body["errors"] == {"kg_data": ["This check did not pass."]}
    assert str(tmp_path) not in response.text


def test_unknown_route(client: TestClient) -> None:
    assert_error(client.get("/v1/nowhere"), 404, ErrorCode.NOT_FOUND)


def test_wrong_method_keeps_the_allow_header(client: TestClient) -> None:
    response = client.delete("/v1/health")
    assert_error(response, 405, ErrorCode.METHOD_NOT_ALLOWED)
    assert response.headers["Allow"] == "GET"


def test_validation_errors_are_field_keyed(client: TestClient) -> None:
    body = assert_error(client.get("/test/typed?count=many"), 422, ErrorCode.VALIDATION_FAILED)
    assert set(body["errors"]) == {"count"}
    assert "many" not in str(body)


def test_crashes_are_masked(client: TestClient) -> None:
    response = client.get("/test/crash")
    body = assert_error(response, 500, ErrorCode.INTERNAL_ERROR)
    assert "hunter2" not in response.text
    assert "/srv" not in response.text
    assert "Traceback" not in response.text
    assert body["message"] == "An unexpected error occurred. Quote the request ID if you report it."
    assert response.headers["X-Content-Type-Options"] == "nosniff"


def test_internal_domain_errors_are_masked(client: TestClient) -> None:
    response = client.get("/test/config")
    assert_error(response, 500, ErrorCode.CONFIG_INVALID)
    assert "/etc/nutricart" not in response.text


def test_business_errors_keep_their_actionable_message(client: TestClient) -> None:
    body = assert_error(client.get("/test/infeasible"), 422, ErrorCode.INFEASIBLE_PLAN)
    assert body["message"] == "Dinner on day 3 is 14% under the energy target."


def test_oversized_bodies_are_refused_before_routing(
    client: TestClient, settings: Settings
) -> None:
    payload = b"x" * (settings.api.max_body_bytes + 1)
    assert_error(client.post("/v1/health", content=payload), 413, ErrorCode.PAYLOAD_TOO_LARGE)


def test_bodies_of_unknown_length_are_refused(client: TestClient) -> None:
    response = client.post("/v1/health", content=iter([b"chunk"]))
    assert_error(response, 411, ErrorCode.LENGTH_REQUIRED)


def test_clients_are_rate_limited_but_probes_are_not(settings: Settings, clock: FakeClock) -> None:
    limited = api_settings(settings, rate_limit_burst=2, rate_limit_per_minute=6)
    with TestClient(create_app(limited, clock=clock)) as client:
        assert [client.get("/v1/openapi.json").status_code for _ in range(2)] == [200, 200]
        response = client.get("/v1/openapi.json")
        assert_error(response, 429, ErrorCode.RATE_LIMITED)
        assert response.headers["Retry-After"] == "10"
        assert all(client.get("/v1/health").status_code == 200 for _ in range(10))
        clock.now += 10
        assert client.get("/v1/openapi.json").status_code == 200


def test_cors_allows_only_configured_origins(client: TestClient) -> None:
    def preflight(origin: str) -> dict[str, str]:
        return dict(
            client.options(
                "/v1/health",
                headers={"Origin": origin, "Access-Control-Request-Method": "GET"},
            ).headers
        )

    assert (
        preflight("http://localhost:8501")["access-control-allow-origin"] == "http://localhost:8501"
    )
    assert "access-control-allow-origin" not in preflight("https://evil.example")


# --- Planning -----------------------------------------------------------------------------


@pytest.fixture
def planning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: FakeClock
) -> Iterator[TestClient]:
    monkeypatch.setenv("NUTRICART_MODE", "offline")
    monkeypatch.setenv("NUTRICART_PATHS__TRACES_DIR", str(tmp_path / "traces"))
    settings = load_settings(root=PROJECT_ROOT, use_env_file=False)
    with TestClient(create_app(settings, clock=clock)) as test_client:
        yield test_client


NOTES = {note.id: note.note for note in load_notes(PROJECT_ROOT / "data")}


def test_a_note_is_planned_in_the_success_envelope(planning: TestClient) -> None:
    response = planning.post("/v1/plans", json={"note": NOTES["dev-001"]})
    assert response.status_code == 200
    body = response.json()
    assert set(body) == SUCCESS_KEYS
    assert body["data"]["status"] == "ok"
    assert len(body["data"]["plan"]["slots"]) == 21
    assert body["data"]["shopping_list"]["items"]
    assert body["request_id"] == response.headers["X-Request-ID"]


def test_a_note_that_needs_an_answer_succeeds_with_the_question(planning: TestClient) -> None:
    body = planning.post("/v1/plans", json={"note": NOTES["dev-008"]}).json()
    assert body["success"] is True
    assert body["data"]["status"] == "needs_clarification"
    assert body["data"]["clarification"]


def test_an_infeasible_week_is_an_error_naming_each_deviation(planning: TestClient) -> None:
    response = planning.post("/v1/plans", json={"note": NOTES["dev-003"]})
    body = assert_error(response, 422, ErrorCode.INFEASIBLE_PLAN)
    assert body["message"]
    assert body["errors"]["plan"]


def test_an_empty_or_unknown_field_is_a_validation_error(planning: TestClient) -> None:
    body = assert_error(
        planning.post("/v1/plans", json={"note": ""}), 422, ErrorCode.VALIDATION_FAILED
    )
    assert set(body["errors"]) == {"note"}
    assert_error(
        planning.post("/v1/plans", json={"note": "x", "extra": 1}),
        422,
        ErrorCode.VALIDATION_FAILED,
    )
