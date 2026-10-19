# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Composition root of the HTTP interface."""

import time
from collections.abc import Callable

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from nutricart import __version__
from nutricart.config import Settings
from nutricart.interfaces.api.errors import install_error_handlers
from nutricart.interfaces.api.middleware import (
    REQUEST_ID_HEADER,
    BodySizeLimitMiddleware,
    ClientRateLimitMiddleware,
    RequestContextMiddleware,
)
from nutricart.interfaces.api.routes import API_PREFIX, PROBE_PATHS, index_router, router
from nutricart.middleware.ratelimit import KeyedRateLimiter
from nutricart.service import NutriCartService

_DOCS_PATH = "/docs"
_DESCRIPTION = (
    "Research prototype. NutriCart drafts meal plans for a registered dietitian to review; "
    "it is not a medical device and works on synthetic data only."
)


def create_app(
    settings: Settings,
    *,
    service: NutriCartService | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> FastAPI:
    """Build the API.

    Middleware runs outermost first: request context, CORS, body limit, rate limit. That
    order gives every response, including refusals, a request id, security headers and CORS
    headers.

    Args:
        settings: Validated settings.
        service: The application service; built from ``settings`` when omitted.
        clock: Monotonic clock for the rate limiter, injectable for tests.

    Returns:
        The FastAPI application.
    """
    docs_url = _DOCS_PATH if settings.api.docs_enabled else None
    app = FastAPI(
        title="NutriCart API",
        version=__version__,
        description=_DESCRIPTION,
        docs_url=docs_url,
        redoc_url=None,
        openapi_url=f"{API_PREFIX}/openapi.json",
    )
    app.state.service = service or NutriCartService(settings)
    install_error_handlers(app)
    app.include_router(index_router)
    app.include_router(router)

    api = settings.api
    app.add_middleware(
        ClientRateLimitMiddleware,
        limiter=KeyedRateLimiter(
            rate_per_s=api.rate_limit_per_minute / 60,
            burst=api.rate_limit_burst,
            max_keys=api.rate_limit_max_clients,
            clock=clock,
        ),
        exempt_paths=PROBE_PATHS,
    )
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=api.max_body_bytes)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(api.cors_origins),
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type", REQUEST_ID_HEADER, "Idempotency-Key"],
        expose_headers=[REQUEST_ID_HEADER, "Retry-After"],
        allow_credentials=False,
    )
    app.add_middleware(
        RequestContextMiddleware,
        docs_paths=frozenset({docs_url}) if docs_url else frozenset(),
    )
    return app
