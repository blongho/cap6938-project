# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The Kroger cart adapter: sign-in link, code exchange, one add per hand-off, typed failures.

Every response here is invented in Kroger's documented shape; no real Kroger response is
committed, as the developer terms require.
"""

import json
from collections.abc import Callable
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from pydantic import SecretStr

from nutricart.adapters.cart.kroger import KrogerCart
from nutricart.adapters.cart.offline import OfflineCart
from nutricart.adapters.http import build_client
from nutricart.config import Settings
from nutricart.domain import errors
from nutricart.domain.models import CartLine
from nutricart.ports.cart import CartAccount

CLIENT_ID = "kroger_test_client_not_real"
CLIENT_SECRET = "kroger_test_secret_not_real_0001"  # noqa: S105 - invented test value
BASE_URL = "https://api.kroger.com/v1"
REDIRECT = "http://localhost:8501/"
LINES = (
    CartLine(product_id="0000000000001", quantity=2),
    CartLine(product_id="0000000000002", quantity=1),
)
Handler = Callable[[httpx.Request], httpx.Response]


def cart(settings: Settings, handler: Handler, *, keys: bool = True) -> KrogerCart:
    client = build_client(
        BASE_URL,
        allowed_hosts=settings.http.allowed_hosts,
        timeout_s=1.0,
        setting="kroger.base_url",
        transport=httpx.MockTransport(handler),
    )
    return KrogerCart(
        client,
        base_url=BASE_URL,
        client_id=SecretStr(CLIENT_ID) if keys else None,
        client_secret=SecretStr(CLIENT_SECRET) if keys else None,
        scope="cart.basic:write",
        redirect_uri=REDIRECT,
        modality="PICKUP",
    )


def token(refresh: str | None = "invented-refresh-2") -> httpx.Response:
    body: dict[str, object] = {"access_token": "invented-access", "expires_in": 1800}
    if refresh is not None:
        body["refresh_token"] = refresh
    return httpx.Response(200, json=body)


def never(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"unexpected call to {request.url}")


def test_sign_in_link_asks_only_for_the_cart_scope(settings: Settings) -> None:
    url = cart(settings, never).authorization_url("state-123")
    assert url is not None
    parts = urlsplit(url)
    query = parse_qs(parts.query)
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == f"{BASE_URL}/connect/oauth2/authorize"
    assert query == {
        "scope": ["cart.basic:write"],
        "response_type": ["code"],
        "client_id": [CLIENT_ID],
        "redirect_uri": [REDIRECT],
        "state": ["state-123"],
    }
    assert CLIENT_SECRET not in url


def test_connect_exchanges_the_code_for_a_refresh_token(settings: Settings) -> None:
    seen: list[dict[str, list[str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/connect/oauth2/token"
        assert request.headers["Authorization"].startswith("Basic ")
        seen.append(parse_qs(request.content.decode()))
        return token("invented-refresh-1")

    account = cart(settings, handler).connect("code-abc")
    assert account.refresh_token.get_secret_value() == "invented-refresh-1"
    assert seen == [
        {
            "grant_type": ["authorization_code"],
            "code": ["code-abc"],
            "redirect_uri": [REDIRECT],
        }
    ]


def test_add_renews_access_and_sends_every_line_once(settings: Settings) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.url.path.endswith("/token"):
            assert parse_qs(request.content.decode())["refresh_token"] == ["invented-refresh-1"]
            return token("invented-refresh-2")
        return httpx.Response(204)

    account = CartAccount(refresh_token=SecretStr("invented-refresh-1"))
    renewed = cart(settings, handler).add(account, LINES)
    assert renewed.refresh_token.get_secret_value() == "invented-refresh-2"
    put = calls[-1]
    assert (put.method, put.url.path) == ("PUT", "/v1/cart/add")
    assert put.headers["Authorization"] == "Bearer invented-access"
    assert json.loads(put.content) == {
        "items": [
            {"upc": "0000000000001", "quantity": 2, "modality": "PICKUP"},
            {"upc": "0000000000002", "quantity": 1, "modality": "PICKUP"},
        ]
    }
    assert len(calls) == 2


def test_add_keeps_the_consent_when_kroger_does_not_rotate_it(settings: Settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return token(None) if request.url.path.endswith("/token") else httpx.Response(204)

    account = CartAccount(refresh_token=SecretStr("invented-refresh-1"))
    assert cart(settings, handler).add(account, LINES) is account


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (400, errors.ExternalServiceError),
        (429, errors.ExternalRateLimited),
        (503, errors.ExternalUnavailable),
    ],
)
def test_a_refused_add_is_typed_and_not_retried(
    settings: Settings, status: int, expected: type[Exception]
) -> None:
    puts: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/token"):
            return token()
        puts.append(request)
        return httpx.Response(status)

    account = CartAccount(refresh_token=SecretStr("invented-refresh-1"))
    with pytest.raises(expected):
        cart(settings, handler).add(account, LINES)
    assert len(puts) == 1


def test_a_revoked_consent_asks_the_client_to_sign_in_again(settings: Settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/token")
        return httpx.Response(401)

    account = CartAccount(refresh_token=SecretStr("invented-refresh-1"))
    with pytest.raises(errors.ExternalServiceError, match="Connect the Kroger account again"):
        cart(settings, handler).add(account, LINES)


def test_a_timeout_is_typed(settings: Settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(errors.ExternalTimeout):
        cart(settings, handler).connect("code-abc")


def test_missing_keys_are_a_configuration_error(settings: Settings) -> None:
    with pytest.raises(errors.ConfigError) as caught:
        cart(settings, never, keys=False).authorization_url("state-123")
    assert set(caught.value.errors) == {"KROGER_CLIENT_ID", "KROGER_CLIENT_SECRET"}


def test_tokens_never_appear_in_the_account_repr() -> None:
    account = CartAccount(refresh_token=SecretStr("invented-refresh-1"))
    assert "invented-refresh-1" not in repr(account)


def test_offline_cart_needs_no_sign_in_and_contacts_nothing() -> None:
    offline = OfflineCart()
    assert offline.simulated
    assert offline.authorization_url("state") is None
    account = offline.connect()
    assert offline.add(account, LINES) is account
