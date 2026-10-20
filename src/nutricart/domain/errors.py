# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Typed error hierarchy with stable, machine-readable codes.

Clients branch on ``code``, never on message text, so codes are UPPER_SNAKE and never
renamed. Messages are safe to show a user: internal detail belongs on the chained
``__cause__``, which is logged but never returned.
"""

from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import ClassVar, Final

from pydantic import ValidationError


class ErrorCode(StrEnum):
    """Every error code the system can emit, in one place."""

    VALIDATION_FAILED = "VALIDATION_FAILED"
    PARSE_FAILED = "PARSE_FAILED"
    CONSTRAINT_CONFLICT = "CONSTRAINT_CONFLICT"
    INFEASIBLE_PLAN = "INFEASIBLE_PLAN"
    CONFIG_INVALID = "CONFIG_INVALID"
    EXTERNAL_SERVICE_ERROR = "EXTERNAL_SERVICE_ERROR"
    EXTERNAL_TIMEOUT = "EXTERNAL_TIMEOUT"
    EXTERNAL_RATE_LIMITED = "EXTERNAL_RATE_LIMITED"
    EXTERNAL_UNAVAILABLE = "EXTERNAL_UNAVAILABLE"
    EXTERNAL_MALFORMED_RESPONSE = "EXTERNAL_MALFORMED_RESPONSE"
    CACHE_MISS = "CACHE_MISS"
    RATE_LIMITED = "RATE_LIMITED"
    NOT_FOUND = "NOT_FOUND"
    METHOD_NOT_ALLOWED = "METHOD_NOT_ALLOWED"
    PAYLOAD_TOO_LARGE = "PAYLOAD_TOO_LARGE"
    LENGTH_REQUIRED = "LENGTH_REQUIRED"
    REQUEST_REJECTED = "REQUEST_REJECTED"
    NOT_READY = "NOT_READY"
    INTERNAL_ERROR = "INTERNAL_ERROR"


ERROR_MESSAGES: Final[Mapping[ErrorCode, str]] = {
    ErrorCode.VALIDATION_FAILED: "The request is invalid. Correct the listed fields and try again.",
    ErrorCode.PARSE_FAILED: (
        "The intake note could not be read reliably. Rephrase the note and try again."
    ),
    ErrorCode.CONSTRAINT_CONFLICT: (
        "The client's constraints conflict with each other. Relax one of them and try again."
    ),
    ErrorCode.INFEASIBLE_PLAN: (
        "No safe plan meets the nutrition targets with the available recipes."
    ),
    ErrorCode.CONFIG_INVALID: "The service is misconfigured.",
    ErrorCode.EXTERNAL_SERVICE_ERROR: "A required external service failed.",
    ErrorCode.EXTERNAL_TIMEOUT: "A required external service did not respond in time.",
    ErrorCode.EXTERNAL_RATE_LIMITED: (
        "A required external service is limiting requests. Try again shortly."
    ),
    ErrorCode.EXTERNAL_UNAVAILABLE: "A required external service is unavailable.",
    ErrorCode.EXTERNAL_MALFORMED_RESPONSE: (
        "A required external service returned a response that could not be used."
    ),
    ErrorCode.CACHE_MISS: (
        "The response needed for offline mode is not in the committed fixtures."
    ),
    ErrorCode.RATE_LIMITED: "Too many requests. Wait before trying again.",
    ErrorCode.NOT_FOUND: "The requested resource does not exist.",
    ErrorCode.METHOD_NOT_ALLOWED: "This method is not allowed for the requested resource.",
    ErrorCode.PAYLOAD_TOO_LARGE: "The request body is larger than the service accepts.",
    ErrorCode.LENGTH_REQUIRED: "The request must declare its body length.",
    ErrorCode.REQUEST_REJECTED: "The request could not be processed.",
    ErrorCode.NOT_READY: "The service is not ready to handle requests yet.",
    ErrorCode.INTERNAL_ERROR: (
        "An unexpected error occurred. Quote the request ID if you report it."
    ),
}


class NutriCartError(Exception):
    """Base class for every expected failure.

    Subclasses fix ``code`` and ``retryable`` at class level so that the meaning of a code
    cannot vary between call sites.
    """

    code: ClassVar[ErrorCode] = ErrorCode.INTERNAL_ERROR
    retryable: ClassVar[bool] = False

    def __init__(
        self,
        message: str | None = None,
        *,
        errors: Mapping[str, Sequence[str]] | None = None,
        retry_after_s: float | None = None,
    ) -> None:
        """Create the error.

        Args:
            message: A user-safe message. Defaults to the catalog message for ``code``.
            errors: Field-keyed, user-safe detail messages.
            retry_after_s: Seconds the caller should wait before retrying, when known.
        """
        self.message = message or ERROR_MESSAGES[self.code]
        self.errors: dict[str, list[str]] = {
            key: list(value) for key, value in (errors or {}).items()
        }
        self.retry_after_s = retry_after_s
        super().__init__(self.message)


class InvalidInput(NutriCartError):
    """Caller input failed validation, such as an empty or oversized intake note."""

    code = ErrorCode.VALIDATION_FAILED


class ConfigError(NutriCartError):
    """Configuration is missing or invalid; raised at startup so the process fails fast."""

    code = ErrorCode.CONFIG_INVALID


class ParseError(NutriCartError):
    """The intake note could not be turned into a valid profile after the bounded re-prompt."""

    code = ErrorCode.PARSE_FAILED


class ConstraintConflict(NutriCartError):
    """The parsed constraints are mutually unsatisfiable, so the user must clarify."""

    code = ErrorCode.CONSTRAINT_CONFLICT


class InfeasiblePlan(NutriCartError):
    """No safe plan meets the targets once the repair loop is exhausted (fail closed)."""

    code = ErrorCode.INFEASIBLE_PLAN


class NotFound(NutriCartError):
    """The requested resource does not exist, or no longer does, such as an expired session."""

    code = ErrorCode.NOT_FOUND


class ServiceNotReady(NutriCartError):
    """A readiness check failed; the process is alive but must not receive traffic."""

    code = ErrorCode.NOT_READY


class ExternalServiceError(NutriCartError):
    """An external dependency failed.

    ``service`` names the port (``llm``, ``nutrients`` or ``commerce``) rather than a vendor,
    so traces and error handling stay stable when an adapter is swapped.
    """

    code = ErrorCode.EXTERNAL_SERVICE_ERROR

    def __init__(
        self,
        service: str,
        message: str | None = None,
        *,
        errors: Mapping[str, Sequence[str]] | None = None,
        retry_after_s: float | None = None,
    ) -> None:
        """Create the error.

        Args:
            service: The port whose adapter failed.
            message: A user-safe message. Defaults to the catalog message for ``code``.
            errors: Field-keyed, user-safe detail messages.
            retry_after_s: Seconds the provider asked us to wait, when it said.
        """
        super().__init__(message, errors=errors, retry_after_s=retry_after_s)
        self.service = service


class ExternalTimeout(ExternalServiceError):
    """The provider did not answer within the configured timeout."""

    code = ErrorCode.EXTERNAL_TIMEOUT
    retryable = True


class ExternalRateLimited(ExternalServiceError):
    """The provider (or our own outbound limiter) refused the call for now."""

    code = ErrorCode.EXTERNAL_RATE_LIMITED
    retryable = True


class ExternalUnavailable(ExternalServiceError):
    """The provider answered with a server error (5xx)."""

    code = ErrorCode.EXTERNAL_UNAVAILABLE
    retryable = True


class ExternalMalformedResponse(ExternalServiceError):
    """The provider answered, but the response failed schema validation."""

    code = ErrorCode.EXTERNAL_MALFORMED_RESPONSE
    retryable = True


class CacheMiss(ExternalServiceError):
    """Offline mode needed a response that is not in the committed fixtures.

    Not retryable: asking again cannot make a fixture appear, and falling through to the
    network would break the offline guarantee.
    """

    code = ErrorCode.CACHE_MISS


def validation_messages(
    exc: ValidationError, *, prefix: str = "", whole: str = "settings"
) -> dict[str, list[str]]:
    """Turn a Pydantic error into field-keyed messages without echoing any input value.

    Input values are left out because they can contain secrets or untrusted text.

    Args:
        exc: The validation error.
        prefix: Prepended to every key, such as the name of the file that was validated.
        whole: The key used for errors about the object as a whole.
    """
    messages: dict[str, list[str]] = {}
    for error in exc.errors(include_input=False, include_url=False):
        key = ".".join(str(part) for part in error["loc"]) or whole
        messages.setdefault(f"{prefix}{key}", []).append(error["msg"])
    return messages
