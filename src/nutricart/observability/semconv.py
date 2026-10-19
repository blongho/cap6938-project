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
FALLBACK: Final = "nutricart.fallback"
PROMPT_HASH: Final = "nutricart.prompt.hash"
NOTE_SHA256: Final = "nutricart.note.sha256"
FDC_ID: Final = "nutricart.fdc.id"
STEP: Final = "nutricart.step"
PLAN_STATUS: Final = "nutricart.plan.status"
COST_USD: Final = "nutricart.cost_usd"
ERROR_TYPE: Final = "error.type"
TOKENS_IN: Final = "gen_ai.usage.input_tokens"
TOKENS_OUT: Final = "gen_ai.usage.output_tokens"
REQUEST_MODEL: Final = "gen_ai.request.model"

EVENT_RETRY: Final = "retry"
EVENT_FAULT: Final = "fault.injected"
EVENT_RATE_LIMIT_WAIT: Final = "rate_limit.wait"
EVENT_FALLBACK: Final = "fallback.fixture"
