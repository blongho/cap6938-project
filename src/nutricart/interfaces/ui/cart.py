# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Hand an approved list to the client's store cart, after the client signs in.

Kroger's sign-in opens in a new browser tab and returns there, which is a new Streamlit
session. The two tabs meet through a random ``state``: the planning tab issues it, the
returning tab stores the client's consent under it, and the planning tab reads it back. The
consent lives in this process's memory only and is dropped when the server stops.
"""

import secrets
import threading
from collections import OrderedDict
from typing import Final

import streamlit as st

from nutricart.domain.errors import NutriCartError
from nutricart.domain.models import SessionView
from nutricart.interfaces.ui.text import plain
from nutricart.ports.cart import CartAccount
from nutricart.service import NutriCartService

_STATE_KEY: Final = "cart_state"
_MAX_LINKS: Final = 100


class _Links:
    """Sign-in states this server issued, and the consent each one received."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._links: OrderedDict[str, CartAccount | None] = OrderedDict()

    def issue(self, state: str) -> None:
        with self._lock:
            self._links.setdefault(state, None)
            while len(self._links) > _MAX_LINKS:
                self._links.popitem(last=False)

    def expected(self, state: str) -> bool:
        with self._lock:
            return state in self._links

    def put(self, state: str, account: CartAccount) -> None:
        with self._lock:
            if state in self._links:
                self._links[state] = account

    def get(self, state: str) -> CartAccount | None:
        with self._lock:
            return self._links.get(state)


@st.cache_resource(show_spinner=False)
def _links() -> _Links:
    return _Links()


def finish_sign_in(svc: NutriCartService) -> bool:
    """Complete a sign-in when Kroger returned the browser here; ``True`` if it did."""
    params = st.query_params
    code, state = params.get("code"), params.get("state")
    if not code or not state:
        return False
    st.query_params.clear()
    if not _links().expected(state):
        st.error("This sign-in did not start here. Start it again from the shopping tab.")
        return True
    try:
        _links().put(state, svc.connect_cart(code))
    except NutriCartError as exc:
        st.error(plain(exc.message))
        return True
    st.success("Kroger account connected. Close this tab and return to the NutriCart tab.")
    return True


def send_to_cart(svc: NutriCartService, view: SessionView) -> None:
    """Connect the client's store account once, then send the approved version's items."""
    st.markdown("#### Send to the client's store cart")
    state = st.session_state.setdefault(_STATE_KEY, secrets.token_urlsafe(24))
    _links().issue(state)
    try:
        url = svc.cart_authorization_url(state)
    except NutriCartError as exc:
        st.info(plain(exc.message))
        return
    account = _links().get(state)
    if account is None:
        if url is None:
            st.caption("Offline mode: the cart is simulated and no store is contacted.")
            if st.button("Connect a simulated store account", key="cart-connect"):
                _links().put(state, svc.connect_cart("offline"))
                st.rerun()
        else:
            st.caption(
                "The client signs in on Kroger's page, in a new tab, and allows NutriCart to "
                "add items to their cart. NutriCart cannot place an order."
            )
            st.link_button("Connect the client's Kroger account", url)
            if st.button("I have signed in", key="cart-check"):
                st.rerun()
        return
    st.caption(
        "Sends each matched item to buy, in the shown number of packages. Owned and unmatched "
        "items stay on the checklist. Check every product label before checkout."
    )
    if st.button(f"Add version {view.current.number} to the cart", key="cart-send", type="primary"):
        try:
            receipt, renewed = svc.send_to_cart(
                view.id, account, expected_version=view.current.number
            )
        except NutriCartError as exc:
            st.error(plain(exc.message))
            return
        _links().put(state, renewed)
        packages = sum(line.quantity for line in receipt.lines)
        where = "the simulated cart" if receipt.simulated else f"the {receipt.provider} cart"
        st.success(
            f"Added {len(receipt.lines)} products ({packages} packages) to {where}. "
            f"{receipt.unmatched} unmatched items stay on the checklist."
        )
        if receipt.cart_url is not None:
            st.link_button("Open the cart to review and check out", str(receipt.cart_url))
