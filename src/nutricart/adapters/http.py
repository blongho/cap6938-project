# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The one way adapters get an HTTP client: HTTPS, an allowlisted host, a timeout, no redirects.

Redirects are refused because a redirect could take a request, and its credentials, to a
host outside the allowlist.
"""

from collections.abc import Set

import httpx

from nutricart import __version__
from nutricart.domain.errors import ConfigError

_INVALID = "The configuration is invalid. Each entry in errors names a field or file."


def build_client(
    base_url: str,
    *,
    allowed_hosts: Set[str],
    timeout_s: float,
    setting: str,
    transport: httpx.BaseTransport | None = None,
) -> httpx.Client:
    """Return a client for ``base_url``, or fail at startup if the URL is not allowed.

    Args:
        base_url: The service's API root.
        allowed_hosts: Hosts the process may contact.
        timeout_s: Connect, read, write and pool timeout, in seconds.
        setting: The configuration field that holds ``base_url``, named in the error.
        transport: Replaces the network, for tests.

    Raises:
        ConfigError: The URL is not HTTPS or its host is not allowlisted.
    """
    url = httpx.URL(base_url)
    if url.scheme != "https" or url.host not in allowed_hosts:
        raise ConfigError(
            _INVALID,
            errors={setting: ["Must be an https URL whose host is in http.allowed_hosts."]},
        )
    return httpx.Client(
        base_url=url,
        timeout=timeout_s,
        follow_redirects=False,
        headers={"User-Agent": f"nutricart/{__version__}"},
        transport=transport,
    )


def retry_after(response: httpx.Response) -> float | None:
    """Seconds a ``Retry-After`` header asks the caller to wait, when it gives a number."""
    try:
        seconds = float(response.headers.get("retry-after", ""))
    except ValueError:
        return None
    return seconds if seconds >= 0 else None
