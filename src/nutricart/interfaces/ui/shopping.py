# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Shopping review and explicit handoff of an approved version."""

from decimal import Decimal, InvalidOperation

import streamlit as st

from nutricart.domain.models import Mode, SessionView
from nutricart.interfaces.ui.cart import send_to_cart
from nutricart.interfaces.ui.text import plain
from nutricart.service import NutriCartService
from nutricart.shopping.units import format_quantity


def shopping(svc: NutriCartService, view: SessionView, mode: Mode) -> None:
    """Present purchase state independently of the meal's required ingredient quantities."""
    result = view.current.result
    if result.shopping_list is None:
        st.info("A shopping list requires a plan that passed automated checks.")
        return
    stale = st.session_state.get("stale_intake", False)
    st.subheader("Shopping checklist")
    if st.button("Back to review", key="back-to-review"):
        st.session_state["next_tab"] = "2 · Review week"
        st.rerun()
    st.info(
        "Recipe checks do not verify product labels. Match "
        "confidence describes names and package sizes only. "
        "Check each selected product's label for allergens."
    )
    st.caption("Uses the Kroger public API when live. Not affiliated with or endorsed by Kroger.")
    if mode == "offline":
        st.info("Demo Market: invented products and prices, not real listings.")
    st.write(
        "Store: "
        + (
            view.store_id
            or svc.settings.commerce.location_name
            or svc.settings.commerce.location_id
            or "No store selected"
        )
    )
    st.caption("Price freshness unavailable. Confirm prices and availability at the store.")
    with st.expander("Choose store"):
        st.caption(
            "Enter a Kroger location ID. Store discovery is "
            "not provided by this adapter. Changing store refreshes "
            "matches and requires approval again."
        )
        with st.form("store-selection"):
            location = st.text_input(
                "Store location ID",
                value=view.store_id or svc.settings.commerce.location_id,
                disabled=mode == "offline",
            )
            submitted = st.form_submit_button(
                "Refresh this store's matches", disabled=stale or mode == "offline"
            )
        if submitted:
            svc.select_store(view.id, location, expected_version=view.current.number)
            st.rerun()
    summary = svc.purchase_summary(view.id)
    rows = summary.lines
    currency, subtotal, unpriced = summary.currency, summary.subtotal, summary.unpriced
    st.write(
        f"**Known purchase subtotal:** {subtotal if subtotal is not None else 'Unavailable'} "
        f"{currency} · **{unpriced} item(s) unpriced**"
    )
    st.caption(
        "Includes pantry items still needed. Owned quantities "
        "are subtracted before whole packages are counted."
    )
    with st.container(border=True):
        _downloads(svc, view, stale=stale)
    group = st.radio(
        "Shopping view", ("To buy", "Check pantry", "Already have", "All items"), horizontal=True
    )
    shown = [
        r
        for r in rows
        if group == "All items"
        or (group == "To buy" and r.remaining > 0)
        or (group == "Check pantry" and r.item.pantry)
        or (group == "Already have" and r.remaining == 0)
    ]
    st.dataframe(
        [
            {
                "Item": r.item.name,
                "Needed": f"{r.item.quantity} {r.item.unit}",
                "Owned": str(r.owned),
                "Remaining": str(r.remaining),
                "Packages": str(r.packages) if r.packages is not None else "Unknown",
                "Price": f"{r.cost} {currency}" if r.cost is not None else "Unavailable",
                "Product": r.product_id or "No match",
                "Label review": "Reviewed by dietitian" if r.label_verified else "Not verified",
            }
            for r in shown
        ],
        hide_index=True,
        width="stretch",
    )
    names = [r.item.name for r in shown]
    if not names:
        st.info("No items in this view. Choose another shopping view to see your list.")
        return
    selected = st.selectbox("Item to review", names, key="purchase-item")
    row = next(r for r in rows if r.item.name == selected)
    with st.container(border=True):
        st.write(
            f"**{plain(selected)}** · {format_quantity(row.item.quantity)} "
            f"{plain(row.item.unit)} needed"
        )
        with st.form(f"pantry-{selected}-{view.current.number}"):
            owned = st.text_input(f"Already own ({row.item.unit})", value=str(row.owned))
            submitted = st.form_submit_button("Update owned quantity", disabled=stale)
        if submitted:
            try:
                amount = Decimal(owned)
            except InvalidOperation:
                st.error("Enter a number in the displayed unit.")
            else:
                svc.set_owned(view.id, selected, amount, expected_version=view.current.number)
                st.rerun()
        match = (
            next((m for m in result.commerce.matches if m.item.name == selected), None)
            if result.commerce
            else None
        )
        if match and match.product_id:
            st.text(match.description or match.product_id)
            st.caption(
                f"Name/package match: {match.confidence:.0%}. This "
                f"is not an allergen confidence score."
            )
            if st.button(
                "Clear label review"
                if row.label_verified
                else "I checked this product label against the current restrictions",
                key=f"verify-{selected}",
                disabled=stale,
            ):
                svc.verify_product(
                    view.id,
                    match.product_id,
                    verified=not row.label_verified,
                    expected_version=view.current.number,
                )
                st.rerun()
            for option in match.alternatives:
                st.text(f"{option.description} · {option.packages} x {option.size or 'package'}")
                if st.button(
                    f"Choose product {option.product_id}",
                    key=f"product-{selected}-{option.product_id}",
                    disabled=stale,
                ):
                    svc.choose_product(
                        view.id, selected, option.product_id, expected_version=view.current.number
                    )
                    st.rerun()
        else:
            st.warning(
                "No store match. Keep this item on the checklist and choose a product at the store."
            )


def _downloads(svc: NutriCartService, view: SessionView, *, stale: bool) -> None:
    """Keep the handoff visible before the detailed shopping controls."""
    if not view.approved or stale:
        st.info("Review and approve your latest changes to unlock downloads.")
    else:
        st.success(f"Approved version {view.current.number}. Downloads reflect this version.")
        st.download_button(
            "Download the list (CSV)",
            svc.session_csv(view.id, expected_version=view.current.number),
            file_name=f"nutricart-shopping-v{view.current.number}.csv",
            mime="text/csv",
        )
        st.download_button(
            "Download printable meal plan & checklist (HTML)",
            svc.printable(view.id, expected_version=view.current.number),
            file_name=f"nutricart-plan-v{view.current.number}.html",
            mime="text/html",
            type="primary",
        )
        send_to_cart(svc, view)
    st.caption("Sessions are temporary. Download your plan and note before leaving.")
    st.download_button(
        "Save intake note and agreed changes (not a resumable session)",
        svc.note_with_changes(view.id),
        file_name="nutricart-note.txt",
        mime="text/plain",
        disabled=stale,
    )
