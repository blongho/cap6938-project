# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The Kroger adapter gets a token, searches products and maps every failure to a type.

Every response here is invented in Kroger's documented shape; no real Kroger response is
committed, as the developer terms require.
"""

import base64
from collections.abc import Callable
from decimal import Decimal
from urllib.parse import parse_qs

import httpx
import pytest
from pydantic import SecretStr

from nutricart.adapters.commerce.kroger import KrogerCommerce
from nutricart.adapters.http import build_client
from nutricart.config import Settings
from nutricart.domain import errors
from nutricart.registry import commerce_names, create_commerce
from tests.support import FakeClock

CLIENT_ID = "kroger_test_client_not_real"
CLIENT_SECRET = "kroger_test_secret_not_real_0001"  # noqa: S105 - invented test value
TOKEN = "invented-access-token"  # noqa: S105 - invented test value
BASE_URL = "https://api.kroger.com/v1"
Handler = Callable[[httpx.Request], httpx.Response]

PRODUCTS = {
    "data": [
        {
            "productId": "0000000000001",
            "description": "Store Brand Large Eggs",
            "brand": "Store Brand",
            "items": [
                {
                    "itemId": "0000000000001",
                    "size": "12 ct",
                    "price": {"regular": 3.49, "promo": 2.99},
                }
            ],
            "images": [],
        },
        {"productId": "0000000000002", "description": "Pasture Eggs", "items": [{}]},
    ],
    "meta": {"pagination": {"start": 0, "limit": 10, "total": 2}},
}


def store(
    settings: Settings,
    handler: Handler,
    *,
    keys: bool = True,
    clock: FakeClock | None = None,
) -> KrogerCommerce:
    client = build_client(
        BASE_URL,
        allowed_hosts=settings.http.allowed_hosts,
        timeout_s=1.0,
        setting="kroger.base_url",
        transport=httpx.MockTransport(handler),
    )
    return KrogerCommerce(
        client,
        client_id=SecretStr(CLIENT_ID) if keys else None,
        client_secret=SecretStr(CLIENT_SECRET) if keys else None,
        scope="product.compact",
        refresh_margin_s=60.0,
        clock=clock or FakeClock(),
    )


def token_reply(expires_in: int = 1800) -> httpx.Response:
    return httpx.Response(
        200, json={"access_token": TOKEN, "expires_in": expires_in, "token_type": "bearer"}
    )


class Kroger:
    """Answers the token and products endpoints, recording each request."""

    def __init__(self, products: httpx.Response | None = None) -> None:
        self.requests: list[httpx.Request] = []
        self.products = products or httpx.Response(200, json=PRODUCTS)
        self.tokens = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path.endswith("/connect/oauth2/token"):
            self.tokens += 1
            return token_reply()
        return self.products


def test_search_gets_a_token_then_searches_near_the_store(settings: Settings) -> None:
    kroger = Kroger()
    result = store(settings, kroger).search("eggs", location_id="01400943", limit=10)

    token, search = kroger.requests
    assert token.method == "POST"
    expected = base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
    assert token.headers["Authorization"] == f"Basic {expected}"
    assert parse_qs(token.content.decode()) == {
        "grant_type": ["client_credentials"],
        "scope": ["product.compact"],
    }
    assert search.url.path == "/v1/products"
    assert search.url.params["filter.term"] == "eggs"
    assert search.url.params["filter.limit"] == "10"
    assert search.url.params["filter.locationId"] == "01400943"
    assert search.headers["Authorization"] == f"Bearer {TOKEN}"

    assert result.term == "eggs"
    first, second = result.products
    assert (first.product_id, first.brand, first.size) == ("0000000000001", "Store Brand", "12 ct")
    assert (second.brand, second.size) == (None, None)
    assert first.price == Decimal("2.99")
    assert second.price is None


def test_a_search_without_a_location_sends_none(settings: Settings) -> None:
    kroger = Kroger()
    store(settings, kroger).search("eggs", location_id=None, limit=5)
    assert "filter.locationId" not in kroger.requests[-1].url.params


def test_the_token_is_reused_until_shortly_before_it_expires(settings: Settings) -> None:
    clock = FakeClock()
    kroger = Kroger()
    adapter = store(settings, kroger, clock=clock)
    adapter.search("eggs", location_id=None, limit=5)
    clock.sleep(1800 - 61)
    adapter.search("milk", location_id=None, limit=5)
    assert kroger.tokens == 1
    clock.sleep(2)
    adapter.search("rice", location_id=None, limit=5)
    assert kroger.tokens == 2


def test_a_rejected_token_is_dropped_and_the_retry_gets_a_new_one(settings: Settings) -> None:
    kroger = Kroger(products=httpx.Response(401))
    adapter = store(settings, kroger)
    with pytest.raises(errors.ExternalUnavailable) as caught:
        adapter.search("eggs", location_id=None, limit=5)
    assert caught.value.retryable
    kroger.products = httpx.Response(200, json=PRODUCTS)
    adapter.search("eggs", location_id=None, limit=5)
    assert kroger.tokens == 2


@pytest.mark.parametrize(
    ("status", "error_type", "retryable"),
    [
        (429, errors.ExternalRateLimited, True),
        (500, errors.ExternalUnavailable, True),
        (503, errors.ExternalUnavailable, True),
        (400, errors.ExternalServiceError, False),
        (403, errors.ExternalServiceError, False),
    ],
)
def test_http_failures_map_to_typed_errors(
    settings: Settings, status: int, error_type: type[errors.ExternalServiceError], retryable: bool
) -> None:
    kroger = Kroger(products=httpx.Response(status, headers={"Retry-After": "2"}))
    with pytest.raises(error_type) as caught:
        store(settings, kroger).search("eggs", location_id=None, limit=5)
    assert caught.value.retryable is retryable
    assert caught.value.service == "commerce"
    if status == 429:
        assert caught.value.retry_after_s == 2.0


def test_refused_credentials_are_not_retried_and_never_echoed(settings: Settings) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "invalid_client"})

    with pytest.raises(errors.ExternalServiceError) as caught:
        store(settings, refuse).search("eggs", location_id=None, limit=5)
    assert caught.value.retryable is False
    assert CLIENT_SECRET not in str(caught.value)
    assert CLIENT_ID not in str(caught.value)


def test_timeouts_connection_failures_and_bad_bodies_are_typed(settings: Settings) -> None:
    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    def refused(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    def bad_token(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"access_token": ""})

    with pytest.raises(errors.ExternalTimeout):
        store(settings, timeout).search("eggs", location_id=None, limit=5)
    with pytest.raises(errors.ExternalUnavailable):
        store(settings, refused).search("eggs", location_id=None, limit=5)
    with pytest.raises(errors.ExternalMalformedResponse):
        store(settings, bad_token).search("eggs", location_id=None, limit=5)
    malformed = Kroger(products=httpx.Response(200, json={"data": [{"productId": "../x"}]}))
    with pytest.raises(errors.ExternalMalformedResponse):
        store(settings, malformed).search("eggs", location_id=None, limit=5)


def test_a_search_without_keys_is_a_configuration_error(settings: Settings) -> None:
    kroger = Kroger()
    with pytest.raises(errors.ConfigError) as caught:
        store(settings, kroger, keys=False).search("eggs", location_id=None, limit=5)
    assert set(caught.value.errors) == {"KROGER_CLIENT_ID", "KROGER_CLIENT_SECRET"}
    assert kroger.requests == []


def test_the_registry_builds_the_configured_store(settings: Settings) -> None:
    assert "kroger" in commerce_names()
    assert create_commerce(settings).name == "kroger"


def test_an_unknown_store_name_is_a_configuration_error(settings: Settings) -> None:
    changed = settings.model_copy(
        update={"commerce": settings.commerce.model_copy(update={"provider": "nope"})}
    )
    with pytest.raises(errors.ConfigError) as caught:
        create_commerce(changed)
    assert "commerce.provider" in caught.value.errors


@pytest.mark.parametrize(
    ("price", "expected"),
    [
        ({"regular": 3.49, "promo": 0}, "3.49"),
        ({"regular": 3.49, "promo": 3.99}, "3.49"),
        ({"regular": 3.499, "promo": 0}, "3.50"),
        ({"regular": 0, "promo": 0}, None),
        ({}, None),
    ],
)
def test_the_price_is_the_lower_of_regular_and_a_real_promotion(
    settings: Settings, price: dict[str, float], expected: str | None
) -> None:
    body = {"data": [{"productId": "1", "description": "Eggs", "items": [{"price": price}]}]}
    kroger = Kroger(httpx.Response(200, json=body))
    [product] = store(settings, kroger).search("eggs", location_id="1", limit=1).products
    assert product.price == (Decimal(expected) if expected is not None else None)
