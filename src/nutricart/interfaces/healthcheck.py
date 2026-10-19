# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Container health checks that need no shell or curl in the image."""

import urllib.request
from typing import Final

_WILDCARD_HOSTS: Final = frozenset({"0.0.0.0", "::", ""})  # noqa: S104 - matched, not bound


def probe(host: str, port: int, path: str, *, timeout_s: float) -> int:
    """Return 0 when ``http://host:port/path`` answers 200, else 1.

    A server bound to every interface is probed on loopback.
    """
    target = "127.0.0.1" if host in _WILDCARD_HOSTS else host
    url = f"http://{target}:{port}{path}"
    try:
        with urllib.request.urlopen(url, timeout=timeout_s) as response:
            return 0 if response.status == 200 else 1
    except OSError:
        return 1
