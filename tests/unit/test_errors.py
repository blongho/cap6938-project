# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
import re

import pytest

from nutricart.domain import errors
from nutricart.domain.errors import ERROR_MESSAGES, ErrorCode, NutriCartError

# Codes are a public contract: this list may only grow. Removing or renaming one fails here.
PUBLISHED_CODES = frozenset(
    {
        "VALIDATION_FAILED",
        "PARSE_FAILED",
        "CONSTRAINT_CONFLICT",
        "INFEASIBLE_PLAN",
        "CONFIG_INVALID",
        "EXTERNAL_SERVICE_ERROR",
        "EXTERNAL_TIMEOUT",
        "EXTERNAL_RATE_LIMITED",
        "EXTERNAL_UNAVAILABLE",
        "EXTERNAL_MALFORMED_RESPONSE",
        "CACHE_MISS",
        "RATE_LIMITED",
        "NOT_FOUND",
        "METHOD_NOT_ALLOWED",
        "PAYLOAD_TOO_LARGE",
        "LENGTH_REQUIRED",
        "REQUEST_REJECTED",
        "NOT_READY",
        "INTERNAL_ERROR",
    }
)


def _concrete_errors() -> list[type[NutriCartError]]:
    found: list[type[NutriCartError]] = []
    pending: list[type[NutriCartError]] = [NutriCartError]
    while pending:
        cls = pending.pop()
        found.append(cls)
        pending.extend(cls.__subclasses__())
    return found


def test_published_codes_are_never_removed() -> None:
    assert {code.value for code in ErrorCode} >= PUBLISHED_CODES


@pytest.mark.parametrize("code", list(ErrorCode))
def test_codes_are_upper_snake_with_a_message(code: ErrorCode) -> None:
    assert re.fullmatch(r"[A-Z]+(?:_[A-Z]+)*", code.value)
    assert code.value == code.name
    assert ERROR_MESSAGES[code].strip()


def test_each_error_class_owns_a_distinct_code() -> None:
    codes = [cls.code for cls in _concrete_errors()]
    assert len(codes) == len(set(codes))


@pytest.mark.parametrize(
    ("cls", "retryable"),
    [
        (errors.ExternalTimeout, True),
        (errors.ExternalRateLimited, True),
        (errors.ExternalUnavailable, True),
        (errors.ExternalMalformedResponse, True),
        (errors.CacheMiss, False),
        (errors.ExternalServiceError, False),
    ],
)
def test_only_transient_external_failures_are_retryable(
    cls: type[errors.ExternalServiceError], retryable: bool
) -> None:
    assert cls("llm").retryable is retryable
    assert cls("llm").service == "llm"


def test_domain_errors_are_never_retryable() -> None:
    for cls in (errors.ConfigError, errors.ParseError, errors.InfeasiblePlan):
        assert cls().retryable is False


def test_message_defaults_to_catalog_and_details_are_copied() -> None:
    details = {"field": ["first"]}
    error = errors.ParseError(errors=details, retry_after_s=2.5)
    details["field"].append("mutated later")
    assert error.message == ERROR_MESSAGES[ErrorCode.PARSE_FAILED]
    assert error.errors == {"field": ["first"]}
    assert error.retry_after_s == 2.5
    assert str(error) == error.message


def test_explicit_message_wins() -> None:
    assert errors.InfeasiblePlan("Dinner on day 3 is 14% under target.").message.startswith(
        "Dinner"
    )
