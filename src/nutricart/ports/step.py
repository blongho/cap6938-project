# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""A pipeline step, listed by name in ``config.pipeline.steps`` (system design §12).

Generic over the pipeline state so the orchestrator's state shape can evolve without
changing this contract.
"""

from typing import Protocol


class Step[StateT](Protocol):
    """One stage of the planning pipeline."""

    @property
    def name(self) -> str:
        """Registry name and span name."""
        ...

    def run(self, state: StateT) -> StateT:
        """Return the state after this step."""
        ...
