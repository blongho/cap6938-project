# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""A grocery store's cart, filled on the client's behalf. Never places an order.

Writing to a cart acts on a real person's store account, so it is a separate port from
product search: search runs with the application's own credentials, while a cart needs the
client to sign in and consent once. The returned :class:`CartAccount` is the client's
consent; the caller keeps it for the session only and never stores or logs it.
"""

from dataclasses import dataclass
from typing import Protocol

from pydantic import SecretStr

from nutricart.domain.models import CartLine


@dataclass(frozen=True, slots=True)
class CartAccount:
    """A client's consent to fill their cart: a refresh token, kept in memory only."""

    refresh_token: SecretStr


class CartPort(Protocol):
    """A store cart that NutriCart may add products to."""

    @property
    def name(self) -> str:
        """Registry name, recorded in receipts and logs."""
        ...

    @property
    def simulated(self) -> bool:
        """Whether no store is contacted, as in offline mode."""
        ...

    @property
    def cart_url(self) -> str | None:
        """Where the client reviews the cart and checks out, if the store has such a page."""
        ...

    def authorization_url(self, state: str) -> str | None:
        """The store's sign-in page for consent, or ``None`` when no sign-in is needed."""
        ...

    def connect(self, code: str) -> CartAccount:
        """Exchange the code the sign-in page returned for the client's consent."""
        ...

    def add(self, account: CartAccount, lines: tuple[CartLine, ...]) -> CartAccount:
        """Add every line to the client's cart and return the consent to use next time.

        Not retried: adding twice would double the quantities.
        """
        ...
