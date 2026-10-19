# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Container health check for the API.

Run as ``python -m nutricart.interfaces.api.healthcheck``. It reads the port from settings,
so it can never disagree with the server it probes.
"""

import sys

from nutricart.config import load_settings
from nutricart.interfaces.api.routes import HEALTH_PATH
from nutricart.interfaces.healthcheck import probe


def main() -> int:
    """Return 0 when the liveness probe answers 200, else 1."""
    settings = load_settings()
    return probe(
        settings.api.host,
        settings.api.port,
        HEALTH_PATH,
        timeout_s=settings.api.healthcheck_timeout_s,
    )


if __name__ == "__main__":
    sys.exit(main())
