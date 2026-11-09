# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""A simulated cart for offline mode: accepts every line and contacts no store."""

from pydantic import SecretStr

from nutricart.domain.models import CartLine
from nutricart.ports.cart import CartAccount

_OFFLINE_CODE = "offline"


class OfflineCart:
    """Lets the demo and tests run the whole hand-off with no keys and no network."""

    @property
    def name(self) -> str:
        """Registry name."""
        return "offline"

    @property
    def simulated(self) -> bool:
        """No store is contacted."""
        return True

    @property
    def cart_url(self) -> str | None:
        """There is no cart page to open."""
        return None

    def authorization_url(self, state: str) -> str | None:
        """No sign-in is needed."""
        del state
        return None

    def connect(self, code: str = _OFFLINE_CODE) -> CartAccount:
        """A stand-in consent that holds no real token."""
        del code
        return CartAccount(refresh_token=SecretStr(_OFFLINE_CODE))

    def add(self, account: CartAccount, lines: tuple[CartLine, ...]) -> CartAccount:
        """Accept the lines unchanged."""
        del lines
        return account
