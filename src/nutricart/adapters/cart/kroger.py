# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Kroger's public Cart API, on the client's behalf through an OAuth sign-in.

The client signs in on Kroger's own page and consents to ``cart.basic:write``; Kroger then
returns a code that this adapter exchanges for a refresh token. Each hand-off renews an
access token and calls ``PUT /cart/add``. Kroger's API only adds to a cart: it cannot place
an order, so checkout stays with the client in Kroger's app.

Adding is not idempotent, so a failed add is never retried here. Tokens and the client
secret never reach a log line, a trace or a file.
"""

import logging
from typing import Final
from urllib.parse import urlencode

import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError

from nutricart.adapters.http import build_client, retry_after
from nutricart.config import Settings
from nutricart.domain.errors import (
    ConfigError,
    ExternalMalformedResponse,
    ExternalRateLimited,
    ExternalServiceError,
    ExternalTimeout,
    ExternalUnavailable,
)
from nutricart.domain.models import CartLine
from nutricart.ports.cart import CartAccount

_log = logging.getLogger(__name__)

_SERVICE: Final = "cart"
_AUTHORIZE_PATH: Final = "connect/oauth2/authorize"
_TOKEN_PATH: Final = "connect/oauth2/token"  # noqa: S105 - an endpoint path, not a secret
_ADD_PATH: Final = "cart/add"
_CART_URL: Final = "https://www.kroger.com/cart"
_NO_KEY = "The configuration is invalid. Each entry in errors names a field or file."
_SIGN_IN_AGAIN = "Kroger did not accept the sign-in. Connect the Kroger account again."
_REFUSED = "Kroger refused to add the items to the cart."


class _Token(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    access_token: str = Field(min_length=1)
    refresh_token: str | None = None


class KrogerCart:
    """Calls Kroger's OAuth endpoints and ``/cart/add``."""

    def __init__(
        self,
        client: httpx.Client,
        *,
        base_url: str,
        client_id: SecretStr | None,
        client_secret: SecretStr | None,
        scope: str,
        redirect_uri: str,
        modality: str,
    ) -> None:
        """Create the adapter.

        Args:
            client: A client from :func:`nutricart.adapters.http.build_client`.
            base_url: The API root, for the sign-in link the browser opens.
            client_id: The application's id; ``None`` when Kroger keys are not configured.
            client_secret: As ``client_id``.
            scope: The OAuth scope the client is asked to grant.
            redirect_uri: Where Kroger returns the browser; registered with the application.
            modality: ``PICKUP`` or ``DELIVERY``, as Kroger's cart expects.
        """
        self._client = client
        self._base_url = base_url.rstrip("/")
        self._client_id = client_id
        self._client_secret = client_secret
        self._scope = scope
        self._redirect_uri = redirect_uri
        self._modality = modality

    @property
    def name(self) -> str:
        """Registry name."""
        return "kroger"

    @property
    def simulated(self) -> bool:
        """A real store is contacted."""
        return False

    @property
    def cart_url(self) -> str | None:
        """Kroger's cart page, where the client reviews the items and checks out."""
        return _CART_URL

    def authorization_url(self, state: str) -> str | None:
        """Kroger's sign-in and consent page; ``state`` comes back with the code.

        Raises:
            ConfigError: The Kroger keys are not configured.
        """
        client_id, _ = self._keys()
        query = urlencode(
            {
                "scope": self._scope,
                "response_type": "code",
                "client_id": client_id.get_secret_value(),
                "redirect_uri": self._redirect_uri,
                "state": state,
            }
        )
        return f"{self._base_url}/{_AUTHORIZE_PATH}?{query}"

    def connect(self, code: str) -> CartAccount:
        """Exchange the sign-in code for the client's refresh token.

        Raises:
            ExternalServiceError: Kroger did not accept the code, for example an expired one.
        """
        token = self._token(
            {"grant_type": "authorization_code", "code": code, "redirect_uri": self._redirect_uri}
        )
        if not token.refresh_token:
            raise ExternalMalformedResponse(_SERVICE)
        return CartAccount(refresh_token=SecretStr(token.refresh_token))

    def add(self, account: CartAccount, lines: tuple[CartLine, ...]) -> CartAccount:
        """Renew access and add every line to the client's cart in one request.

        Raises:
            ExternalServiceError: The consent was revoked or Kroger refused the items.
            ExternalRateLimited, ExternalUnavailable, ExternalTimeout: Kroger did not answer
                normally. The caller decides whether to try again, since a request that timed
                out may still have added the items.
        """
        token = self._token(
            {
                "grant_type": "refresh_token",
                "refresh_token": account.refresh_token.get_secret_value(),
            }
        )
        response = self._send(
            "PUT",
            _ADD_PATH,
            json={
                "items": [
                    {"upc": line.product_id, "quantity": line.quantity, "modality": self._modality}
                    for line in lines
                ]
            },
            headers={"Authorization": f"Bearer {token.access_token}"},
        )
        _raise_for_status(response, refused=_REFUSED)
        _log.info("cart.added", extra={"fields": {"lines": len(lines)}})
        renewed = token.refresh_token
        return CartAccount(refresh_token=SecretStr(renewed)) if renewed else account

    def _keys(self) -> tuple[SecretStr, SecretStr]:
        if self._client_id is None or self._client_secret is None:
            raise ConfigError(
                _NO_KEY,
                errors={
                    "KROGER_CLIENT_ID": ["Set it to fill a Kroger cart."],
                    "KROGER_CLIENT_SECRET": ["Set it to fill a Kroger cart."],
                },
            )
        return self._client_id, self._client_secret

    def _token(self, form: dict[str, str]) -> _Token:
        client_id, client_secret = self._keys()
        response = self._send(
            "POST",
            _TOKEN_PATH,
            data=form,
            auth=httpx.BasicAuth(client_id.get_secret_value(), client_secret.get_secret_value()),
        )
        _raise_for_status(response, refused=_SIGN_IN_AGAIN)
        try:
            return _Token.model_validate_json(response.content)
        except ValidationError as exc:
            raise ExternalMalformedResponse(_SERVICE) from exc

    def _send(self, method: str, path: str, **kwargs: object) -> httpx.Response:
        try:
            return self._client.request(method, path, **kwargs)  # type: ignore[arg-type]
        except httpx.TimeoutException as exc:
            raise ExternalTimeout(_SERVICE) from exc
        except httpx.HTTPError as exc:
            raise ExternalUnavailable(_SERVICE) from exc


def create(settings: Settings) -> KrogerCart:
    """Build the adapter from settings."""
    client = build_client(
        str(settings.kroger.base_url),
        allowed_hosts=settings.http.allowed_hosts,
        timeout_s=settings.kroger.timeout_s,
        setting="kroger.base_url",
    )
    return KrogerCart(
        client,
        base_url=str(settings.kroger.base_url),
        client_id=settings.secret("KROGER_CLIENT_ID"),
        client_secret=settings.secret("KROGER_CLIENT_SECRET"),
        scope=settings.kroger.cart_scope,
        redirect_uri=settings.kroger.redirect_uri,
        modality=settings.kroger.cart_modality,
    )


def _raise_for_status(response: httpx.Response, *, refused: str) -> None:
    status = response.status_code
    if status < 400:
        return
    _log.warning("cart.http_error", extra={"fields": {"status": status}})
    if status == 429:
        raise ExternalRateLimited(_SERVICE, retry_after_s=retry_after(response))
    if status >= 500:
        raise ExternalUnavailable(_SERVICE)
    raise ExternalServiceError(_SERVICE, refused)
