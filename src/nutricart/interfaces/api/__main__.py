# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""``nutricart-api``: run the HTTP interface with the configured host and port."""

import uvicorn

from nutricart import __version__
from nutricart.config import load_settings
from nutricart.interfaces.api.app import create_app
from nutricart.observability.logging import configure_logging
from nutricart.observability.redaction import Redactor


def main() -> None:
    """Load settings (failing fast if invalid), configure logging and serve."""
    settings = load_settings()
    configure_logging(
        settings.logging.level,
        redactor=Redactor(settings.secret_values()),
        static_fields={"service": "nutricart-api", "mode": settings.mode, "version": __version__},
    )
    uvicorn.run(
        create_app(settings),
        host=settings.api.host,
        port=settings.api.port,
        log_config=None,
        access_log=False,
        server_header=False,
        proxy_headers=False,
    )


if __name__ == "__main__":
    main()
