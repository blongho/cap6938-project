# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Container health check for the demo: Streamlit's own health endpoint answers 200.

Run as ``python -m nutricart.interfaces.ui.healthcheck``.
"""

import sys
from typing import Final

from nutricart.config import load_settings
from nutricart.interfaces.healthcheck import probe

HEALTH_PATH: Final = "/_stcore/health"


def main() -> int:
    """Return 0 when the demo's server answers, else 1."""
    settings = load_settings()
    return probe(
        settings.ui.host, settings.ui.port, HEALTH_PATH, timeout_s=settings.ui.healthcheck_timeout_s
    )


if __name__ == "__main__":
    sys.exit(main())
