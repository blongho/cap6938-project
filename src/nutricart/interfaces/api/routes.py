# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""HTTP routes. Each handler adapts HTTP to one service call and nothing more.

Everything is versioned under ``/v1`` except the index at ``/``, which only points to the
versioned paths and so never needs a version of its own.
"""

from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, FastAPI, Request

from nutricart import __version__
from nutricart.domain.errors import ServiceNotReady
from nutricart.domain.models import (
    ApiIndex,
    ErrorEnvelope,
    HealthData,
    Readiness,
    SuccessEnvelope,
)
from nutricart.interfaces.api.errors import request_id_or_new
from nutricart.service import NutriCartService

API_PREFIX: Final = "/v1"
HEALTH_PATH: Final = f"{API_PREFIX}/health"
READY_PATH: Final = f"{API_PREFIX}/ready"
PROBE_PATHS: Final = frozenset({HEALTH_PATH, READY_PATH})

_ERROR_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    429: {"model": ErrorEnvelope, "description": "Too many requests from this client."},
    500: {"model": ErrorEnvelope, "description": "Unexpected failure; quote the request ID."},
}

router = APIRouter(prefix=API_PREFIX, responses=_ERROR_RESPONSES)
index_router = APIRouter(responses=_ERROR_RESPONSES)


def get_service(request: Request) -> NutriCartService:
    """Resolve the service the app was built with."""
    service: NutriCartService = request.app.state.service
    return service


ServiceDep = Annotated[NutriCartService, Depends(get_service)]


@router.get("/health", summary="Liveness probe", tags=["probes"])
def health() -> SuccessEnvelope[HealthData]:
    """Answer while the process can serve requests at all."""
    return SuccessEnvelope[HealthData](
        message="The service is alive.",
        data=HealthData(version=__version__),
        request_id=request_id_or_new(),
    )


@router.get(
    "/ready",
    summary="Readiness probe",
    tags=["probes"],
    responses={503: {"model": ErrorEnvelope, "description": "A readiness check failed."}},
)
def ready(service: ServiceDep) -> SuccessEnvelope[Readiness]:
    """Answer only when every dependency the service needs is in place."""
    readiness = service.readiness()
    if not readiness.ready:
        raise ServiceNotReady(
            errors={
                check.name: ["This check did not pass."]
                for check in readiness.checks
                if not check.ok
            }
        )
    return SuccessEnvelope[Readiness](
        message="The service is ready.", data=readiness, request_id=request_id_or_new()
    )


@index_router.get("/", summary="API index", tags=["meta"])
def index(request: Request) -> SuccessEnvelope[ApiIndex]:
    """Point a visitor at the docs, the probes and the API contract.

    The docs link is listed only when the interactive docs are enabled, so every link works.
    """
    app: FastAPI = request.app
    links = {"health": HEALTH_PATH, "ready": READY_PATH}
    if app.openapi_url:
        links["openapi"] = app.openapi_url
    if app.docs_url:
        links["docs"] = app.docs_url
    return SuccessEnvelope[ApiIndex](
        message="NutriCart API. Follow the links to use it.",
        data=ApiIndex(name=app.title, version=__version__, links=links),
        request_id=request_id_or_new(),
    )
