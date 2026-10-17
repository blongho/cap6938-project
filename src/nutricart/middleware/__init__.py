# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Cross-cutting concerns written once and composed around every adapter (ADR-007, ADR-010).

Adapters never retry, cache, trace, throttle or inject faults themselves: they hand each
outbound call to an :class:`~nutricart.middleware.base.Invoker` built by
:func:`~nutricart.middleware.stack.build_invoker`.
"""
