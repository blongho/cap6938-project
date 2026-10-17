# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The application service: the single entry point every interface calls.

The CLI, API, UI and evaluation harness hold no business logic. Each one adapts its input
to a call on this class and its result to its own output format.
"""

import tempfile
from pathlib import Path

from nutricart.config import Settings
from nutricart.domain.models import Readiness, ReadinessCheck


class NutriCartService:
    """Use cases of the system. The planning use case lands with the pipeline (step 5)."""

    def __init__(self, settings: Settings) -> None:
        """Create the service from validated settings."""
        self._settings = settings

    @property
    def settings(self) -> Settings:
        """The settings this service was built with."""
        return self._settings

    def readiness(self) -> Readiness:
        """Check what the service needs before it may take traffic.

        Checks report only a name and a pass/fail flag: paths and hosts stay out of
        responses.
        """
        checks = [
            ReadinessCheck(
                name="kg_data", ok=self._settings.resolve(self._settings.paths.kg_dir).is_dir()
            )
        ]
        if self._settings.tracing.enabled:
            checks.append(
                ReadinessCheck(
                    name="trace_storage",
                    ok=_is_writable(self._settings.resolve(self._settings.paths.traces_dir)),
                )
            )
        return Readiness(checks=tuple(checks))


def _is_writable(directory: Path) -> bool:
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=directory):
            return True
    except OSError:
        return False
