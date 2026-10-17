# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""ASGI middleware: request ids, security headers, body limits and per-client rate limits.

Written as plain ASGI rather than ``BaseHTTPMiddleware`` so responses stream untouched and
the request context survives into exception handling.
"""

import logging
import math
import re
import time
import uuid
from typing import Final

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from nutricart.domain.errors import ErrorCode
from nutricart.interfaces.api.errors import error_response
from nutricart.middleware.ratelimit import KeyedRateLimiter
from nutricart.observability.context import request_scope

_log = logging.getLogger(__name__)

REQUEST_ID_HEADER: Final = "X-Request-ID"
_REQUEST_ID_PATTERN: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{7,127}$")
_MAX_LOGGED_PATH: Final = 200
_SECURITY_HEADERS: Final = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "Cross-Origin-Resource-Policy": "same-origin",
}
_API_CSP: Final = "default-src 'none'; frame-ancestors 'none'"
# The interactive docs page loads Swagger UI from jsDelivr with an inline bootstrap script.
_DOCS_CSP: Final = (
    "default-src 'self'; script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "img-src 'self' data: https://fastapi.tiangolo.com; frame-ancestors 'none'"
)


def accept_request_id(candidate: str | None) -> str:
    """Use the caller's request id when it is well-formed, otherwise mint one.

    A malformed id is replaced rather than rejected, so tracing never blocks a request.
    """
    if candidate and _REQUEST_ID_PATTERN.fullmatch(candidate):
        return candidate
    return str(uuid.uuid4())


class RequestContextMiddleware:
    """Outermost layer: binds the request id, stamps headers, logs, and masks crashes."""

    def __init__(self, app: ASGIApp, *, docs_paths: frozenset[str]) -> None:
        """Wrap ``app``; ``docs_paths`` get the relaxed CSP the docs page needs."""
        self.app = app
        self._docs_paths = docs_paths

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Handle one ASGI connection."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_id = accept_request_id(Headers(scope=scope).get(REQUEST_ID_HEADER))
        path = str(scope.get("path", ""))
        csp = _DOCS_CSP if path in self._docs_paths else _API_CSP
        started = time.perf_counter()
        status = 500
        response_started = False

        async def send_with_headers(message: Message) -> None:
            nonlocal status, response_started
            if message["type"] == "http.response.start":
                response_started = True
                status = int(message["status"])
                headers = MutableHeaders(scope=message)
                headers[REQUEST_ID_HEADER] = request_id
                headers.setdefault("Content-Security-Policy", csp)
                for name, value in _SECURITY_HEADERS.items():
                    headers.setdefault(name, value)
            await send(message)

        with request_scope(request_id):
            try:
                await self.app(scope, receive, send_with_headers)
            except Exception:
                _log.exception("request.failed")
                if response_started:
                    raise
                response = error_response(ErrorCode.INTERNAL_ERROR)
                await response(scope, receive, send_with_headers)
            finally:
                _log.info(
                    "request.completed",
                    extra={
                        "fields": {
                            "method": scope.get("method"),
                            "path": path[:_MAX_LOGGED_PATH],
                            "status": status,
                            "duration_ms": round((time.perf_counter() - started) * 1000, 3),
                        }
                    },
                )


class BodySizeLimitMiddleware:
    """Rejects oversized bodies before any handler reads them.

    The ASGI server enforces that the body matches ``Content-Length``, so checking the header
    bounds the body. Chunked bodies of unknown length are refused.
    """

    def __init__(self, app: ASGIApp, *, max_bytes: int) -> None:
        """Wrap ``app``."""
        self.app = app
        self._max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Handle one ASGI connection."""
        if scope["type"] == "http":
            headers = Headers(scope=scope)
            length = headers.get("content-length")
            if length is not None:
                if not length.isdigit():
                    await error_response(ErrorCode.REQUEST_REJECTED)(scope, receive, send)
                    return
                if int(length) > self._max_bytes:
                    await error_response(ErrorCode.PAYLOAD_TOO_LARGE)(scope, receive, send)
                    return
            elif "transfer-encoding" in headers:
                await error_response(ErrorCode.LENGTH_REQUIRED)(scope, receive, send)
                return
        await self.app(scope, receive, send)


class ClientRateLimitMiddleware:
    """Per-client-address token buckets; probe paths are exempt so health checks never fail.

    The client address is the socket peer. Forwarded headers are ignored because they are
    trivially spoofed and the API is not deployed behind a trusted proxy.
    """

    def __init__(
        self, app: ASGIApp, *, limiter: KeyedRateLimiter, exempt_paths: frozenset[str]
    ) -> None:
        """Wrap ``app``."""
        self.app = app
        self._limiter = limiter
        self._exempt = exempt_paths

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Handle one ASGI connection."""
        if scope["type"] == "http" and scope.get("path") not in self._exempt:
            client = scope.get("client")
            wait = self._limiter.try_acquire(client[0] if client else "unknown")
            if wait > 0.0:
                response = error_response(
                    ErrorCode.RATE_LIMITED, headers={"Retry-After": str(math.ceil(wait))}
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)
