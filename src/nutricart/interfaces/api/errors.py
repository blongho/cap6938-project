# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The one place error codes become HTTP statuses and envelopes.

Handlers never assemble error JSON themselves: everything goes through :func:`error_response`,
so every failure has the same shape, a stable code and the request id, and never a stack
trace or internal detail.
"""

import logging
import uuid
from collections.abc import Mapping, Sequence
from typing import Final

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from nutricart.domain.errors import ERROR_MESSAGES, ErrorCode, NutriCartError
from nutricart.domain.models import ErrorEnvelope
from nutricart.observability.context import current_request_id

_log = logging.getLogger(__name__)

HTTP_STATUS: Final[Mapping[ErrorCode, int]] = {
    ErrorCode.VALIDATION_FAILED: 422,
    ErrorCode.PARSE_FAILED: 422,
    ErrorCode.CONSTRAINT_CONFLICT: 409,
    ErrorCode.INFEASIBLE_PLAN: 422,
    ErrorCode.CONFIG_INVALID: 500,
    ErrorCode.EXTERNAL_SERVICE_ERROR: 502,
    ErrorCode.EXTERNAL_TIMEOUT: 504,
    ErrorCode.EXTERNAL_RATE_LIMITED: 503,
    ErrorCode.EXTERNAL_UNAVAILABLE: 503,
    ErrorCode.EXTERNAL_MALFORMED_RESPONSE: 502,
    ErrorCode.CACHE_MISS: 503,
    ErrorCode.RATE_LIMITED: 429,
    ErrorCode.NOT_FOUND: 404,
    ErrorCode.METHOD_NOT_ALLOWED: 405,
    ErrorCode.PAYLOAD_TOO_LARGE: 413,
    ErrorCode.LENGTH_REQUIRED: 411,
    ErrorCode.REQUEST_REJECTED: 400,
    ErrorCode.NOT_READY: 503,
    ErrorCode.INTERNAL_ERROR: 500,
}

# Codes whose cause is internal: the client gets the catalog message, never the raised one.
_MASKED: Final = frozenset({ErrorCode.CONFIG_INVALID, ErrorCode.INTERNAL_ERROR})

_CODE_FOR_HTTP_STATUS: Final[Mapping[int, ErrorCode]] = {
    404: ErrorCode.NOT_FOUND,
    405: ErrorCode.METHOD_NOT_ALLOWED,
    411: ErrorCode.LENGTH_REQUIRED,
    413: ErrorCode.PAYLOAD_TOO_LARGE,
    429: ErrorCode.RATE_LIMITED,
}


def request_id_or_new() -> str:
    """The current request id, or a fresh one outside a request."""
    return current_request_id() or str(uuid.uuid4())


def error_response(
    code: ErrorCode,
    *,
    message: str | None = None,
    errors: Mapping[str, Sequence[str]] | None = None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    """Build the error envelope response for ``code``."""
    envelope = ErrorEnvelope(
        message=ERROR_MESSAGES[code] if code in _MASKED or message is None else message,
        code=code,
        errors={key: list(value) for key, value in (errors or {}).items()},
        request_id=request_id_or_new(),
    )
    return JSONResponse(
        status_code=HTTP_STATUS[code],
        content=envelope.model_dump(mode="json"),
        headers=dict(headers or {}),
    )


def install_error_handlers(app: FastAPI) -> None:
    """Register the handlers that translate every expected failure into the envelope."""

    @app.exception_handler(NutriCartError)
    async def _domain_error(_: Request, exc: NutriCartError) -> JSONResponse:
        if exc.code in _MASKED:
            _log.error("request.internal_error", exc_info=exc)
        headers = (
            {"Retry-After": str(max(1, round(exc.retry_after_s)))}
            if exc.retry_after_s is not None
            else None
        )
        return error_response(exc.code, message=exc.message, errors=exc.errors, headers=headers)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        errors: dict[str, list[str]] = {}
        for error in exc.errors():
            location = [str(part) for part in error.get("loc", ())]
            key = ".".join(location[1:]) or (location[0] if location else "request")
            errors.setdefault(key, []).append(str(error.get("msg", "Invalid value.")))
        return error_response(ErrorCode.VALIDATION_FAILED, errors=errors)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = _CODE_FOR_HTTP_STATUS.get(
            exc.status_code,
            ErrorCode.INTERNAL_ERROR if exc.status_code >= 500 else ErrorCode.REQUEST_REJECTED,
        )
        return error_response(code, headers=exc.headers)
