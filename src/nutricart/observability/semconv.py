# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Span attribute names shared by the middleware that writes them and the exporter that reads them.

Token counts use the OpenTelemetry GenAI semantic conventions; project-specific attributes
use the ``nutricart.`` namespace.
"""

from typing import Final

RUN_ID: Final = "nutricart.run_id"
SERVICE: Final = "nutricart.service"
OPERATION: Final = "nutricart.operation"
ATTEMPT: Final = "nutricart.attempt"
ERROR_CODE: Final = "nutricart.error_code"
CACHE_HIT: Final = "nutricart.cache.hit"
COST_USD: Final = "nutricart.cost_usd"
ERROR_TYPE: Final = "error.type"
TOKENS_IN: Final = "gen_ai.usage.input_tokens"
TOKENS_OUT: Final = "gen_ai.usage.output_tokens"

EVENT_RETRY: Final = "retry"
EVENT_FAULT: Final = "fault.injected"
EVENT_RATE_LIMIT_WAIT: Final = "rate_limit.wait"
