# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The Kroger public API: product search with a client-credentials token.

Retry, rate limiting, fault injection and tracing come from the middleware chain. The
adapter only translates a search into HTTP calls and the reply, or the failure, into the
port's types. It holds one short-lived access token in memory and renews it shortly before
it expires; the token and the client secret never reach a log line, a trace or a file.

Kroger's terms forbid keeping or redistributing its responses, so nothing this adapter
returns is cached or recorded; offline runs replay hand-written products instead.
"""

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Final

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
from nutricart.domain.models import ProductId, ProductSearchResult, StoreLocationId, StoreProduct

_log = logging.getLogger(__name__)

_SERVICE: Final = "commerce"
_TEXT_MAX: Final = 200
_TOKEN_PATH: Final = "connect/oauth2/token"  # noqa: S105 - an endpoint path, not a secret
_PRODUCTS_PATH: Final = "products"
_NO_KEY = "The configuration is invalid. Each entry in errors names a field or file."
_REFUSED = "Kroger refused the request."
_CENT: Final = Decimal("0.01")


class _Reply(BaseModel):
    """Only the fields NutriCart reads; Kroger adds fields over time."""

    model_config = ConfigDict(extra="ignore", frozen=True)


class _Token(_Reply):
    access_token: str = Field(min_length=1)
    expires_in: int = Field(gt=0)


class _Price(_Reply):
    regular: Decimal | None = None
    promo: Decimal | None = None


class _Item(_Reply):
    size: str | None = None
    price: _Price | None = None


class _Product(_Reply):
    productId: ProductId  # noqa: N815 - the API's field name
    description: str = Field(min_length=1)
    brand: str | None = None
    items: tuple[_Item, ...] = ()


class _Products(_Reply):
    data: tuple[_Product, ...] = ()


@dataclass(frozen=True, slots=True)
class _Credentials:
    client_id: SecretStr
    client_secret: SecretStr


class KrogerCommerce:
    """Calls Kroger's ``/connect/oauth2/token`` and ``/products`` endpoints."""

    def __init__(
        self,
        client: httpx.Client,
        *,
        client_id: SecretStr | None,
        client_secret: SecretStr | None,
        scope: str,
        refresh_margin_s: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Create the adapter.

        Args:
            client: A client from :func:`nutricart.adapters.http.build_client`.
            client_id: ``None`` in offline mode, where the adapter is never reached.
            client_secret: As ``client_id``; a call without both fails with a configuration
                error.
            scope: The OAuth scope requested with each token.
            refresh_margin_s: A token is renewed this long before it expires.
            clock: Monotonic clock, injectable for tests.
        """
        self._client = client
        self._credentials = (
            _Credentials(client_id, client_secret)
            if client_id is not None and client_secret is not None
            else None
        )
        self._scope = scope
        self._margin_s = refresh_margin_s
        self._clock = clock
        self._lock = threading.Lock()
        self._token: tuple[str, float] | None = None

    @property
    def name(self) -> str:
        """Registry name."""
        return "kroger"

    def search(
        self, term: str, *, location_id: StoreLocationId | None, limit: int
    ) -> ProductSearchResult:
        """Search products for a term, in Kroger's relevance order.

        Raises:
            ExternalTimeout: No reply within the timeout.
            ExternalRateLimited: HTTP 429.
            ExternalUnavailable: HTTP 5xx, a connection failure, or a token Kroger no longer
                accepts; the retry then asks for a new token.
            ExternalMalformedResponse: The reply could not be read.
            ExternalServiceError: Kroger refused the credentials or the request. Not retried.
            ConfigError: The Kroger keys are not configured.
        """
        params = {"filter.term": term, "filter.limit": str(limit)}
        if location_id:
            params["filter.locationId"] = location_id
        token = self._access_token()
        response = self._send(
            "GET",
            _PRODUCTS_PATH,
            params=params,
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        )
        if response.status_code == 401:
            with self._lock:
                self._token = None
            raise ExternalUnavailable(_SERVICE)
        _raise_for_status(response)
        try:
            products = _Products.model_validate_json(response.content).data
        except ValidationError as exc:
            raise ExternalMalformedResponse(_SERVICE) from exc
        return ProductSearchResult(
            term=term,
            products=tuple(
                StoreProduct(
                    product_id=product.productId,
                    description=product.description.strip()[:_TEXT_MAX],
                    brand=_text(product.brand),
                    size=next((size for item in product.items if (size := _text(item.size))), None),
                    price=next((price for item in product.items if (price := _price(item))), None),
                )
                for product in products
            ),
        )

    def _access_token(self) -> str:
        if self._credentials is None:
            raise ConfigError(
                _NO_KEY,
                errors={
                    "KROGER_CLIENT_ID": ["Set it to search Kroger products."],
                    "KROGER_CLIENT_SECRET": ["Set it to search Kroger products."],
                },
            )
        with self._lock:
            now = self._clock()
            if self._token is not None and now < self._token[1]:
                return self._token[0]
            response = self._send(
                "POST",
                _TOKEN_PATH,
                data={"grant_type": "client_credentials", "scope": self._scope},
                auth=httpx.BasicAuth(
                    self._credentials.client_id.get_secret_value(),
                    self._credentials.client_secret.get_secret_value(),
                ),
            )
            _raise_for_status(response)
            try:
                token = _Token.model_validate_json(response.content)
            except ValidationError as exc:
                raise ExternalMalformedResponse(_SERVICE) from exc
            expires_at = now + max(token.expires_in - self._margin_s, 0.0)
            self._token = (token.access_token, expires_at)
            return token.access_token

    def _send(self, method: str, path: str, **kwargs: object) -> httpx.Response:
        try:
            return self._client.request(method, path, **kwargs)  # type: ignore[arg-type]
        except httpx.TimeoutException as exc:
            raise ExternalTimeout(_SERVICE) from exc
        except httpx.HTTPError as exc:
            raise ExternalUnavailable(_SERVICE) from exc


def create(settings: Settings) -> KrogerCommerce:
    """Registry factory: build the adapter from settings."""
    client = build_client(
        str(settings.kroger.base_url),
        allowed_hosts=settings.http.allowed_hosts,
        timeout_s=settings.kroger.timeout_s,
        setting="kroger.base_url",
    )
    return KrogerCommerce(
        client,
        client_id=settings.secret("KROGER_CLIENT_ID"),
        client_secret=settings.secret("KROGER_CLIENT_SECRET"),
        scope=settings.kroger.scope,
        refresh_margin_s=settings.kroger.token_refresh_margin_s,
    )


def _price(item: _Item) -> Decimal | None:
    """The package's price today: the promotion when it is lower, else the regular price.

    Kroger sends prices only for a search with a store location, and a promotion of 0 means
    there is none.
    """
    if item.price is None or not item.price.regular or item.price.regular <= 0:
        return None
    price = item.price.regular
    if item.price.promo is not None and 0 < item.price.promo < price:
        price = item.price.promo
    return price.quantize(_CENT, rounding=ROUND_HALF_UP)


def _text(value: str | None) -> str | None:
    text = value.strip()[:_TEXT_MAX] if value else ""
    return text or None


def _raise_for_status(response: httpx.Response) -> None:
    status = response.status_code
    if status < 400:
        return
    _log.warning("commerce.http_error", extra={"fields": {"status": status}})
    if status == 429:
        raise ExternalRateLimited(_SERVICE, retry_after_s=retry_after(response))
    if status >= 500:
        raise ExternalUnavailable(_SERVICE)
    raise ExternalServiceError(_SERVICE, _REFUSED)
