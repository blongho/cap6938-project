# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""``nutricart-demo``: serve the Streamlit demo on the configured host and port.

Streamlit's anonymous usage statistics are switched off, the server runs headless, and the
public address is set, which stops Streamlit from asking a third-party service for this
machine's address. Nothing leaves the machine except the calls NutriCart itself makes.
NutriCart's own logs are JSON lines on standard error, as the API writes them.
"""

import sys
from pathlib import Path

from nutricart import __version__
from nutricart.config import load_settings
from nutricart.observability.logging import configure_logging
from nutricart.observability.redaction import Redactor

_APP = Path(__file__).with_name("streamlit_app.py")
_MISSING = (
    "The demo needs the ui dependency group. Run `uv sync --group ui`, or use "
    "`uv run nox -s demo`.\n"
)


def main() -> int:
    """Load settings (failing fast if invalid), configure logging and hand over to Streamlit."""
    settings = load_settings()
    try:
        from streamlit.web import cli
    except ImportError:
        sys.stderr.write(_MISSING)
        return 2
    configure_logging(
        settings.logging.level,
        redactor=Redactor(settings.secret_values()),
        static_fields={"service": "nutricart-demo", "mode": settings.mode, "version": __version__},
    )
    sys.argv = [
        "streamlit",
        "run",
        str(_APP),
        "--server.address",
        settings.ui.host,
        "--server.port",
        str(settings.ui.port),
        "--server.headless",
        "true",
        "--browser.serverAddress",
        settings.ui.public_address,
        "--server.fileWatcherType",
        "none",
        "--browser.gatherUsageStats",
        "false",
        "--global.developmentMode",
        "false",
        "--client.toolbarMode",
        "minimal",
    ]
    result: int = cli.main()
    return result


if __name__ == "__main__":
    sys.exit(main())
