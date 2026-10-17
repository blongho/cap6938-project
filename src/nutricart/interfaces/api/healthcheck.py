# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Container health check that needs no shell or curl in the image.

Run as ``python -m nutricart.interfaces.api.healthcheck``. It reads the port from settings,
so it can never disagree with the server it probes.
"""

import sys
import urllib.request
from typing import Final

from nutricart.config import load_settings
from nutricart.interfaces.api.routes import HEALTH_PATH

_WILDCARD_HOSTS: Final = frozenset({"0.0.0.0", "::", ""})  # noqa: S104 - matched, not bound


def main() -> int:
    """Return 0 when the liveness probe answers 200, else 1."""
    settings = load_settings()
    host = "127.0.0.1" if settings.api.host in _WILDCARD_HOSTS else settings.api.host
    url = f"http://{host}:{settings.api.port}{HEALTH_PATH}"
    try:
        with urllib.request.urlopen(url, timeout=settings.api.healthcheck_timeout_s) as response:
            return 0 if response.status == 200 else 1
    except OSError:
        return 1


if __name__ == "__main__":
    sys.exit(main())
