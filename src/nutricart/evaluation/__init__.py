# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The evaluation harness: runs a configuration over a split and scores it (ADR-046).

Run it through nox::

    uv run nox -s eval -- run --config config/ablations/A1.yaml --split dev
    uv run nox -s eval -- report
"""
