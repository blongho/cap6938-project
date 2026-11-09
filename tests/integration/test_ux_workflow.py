# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Review integrity, reversible edits and version-bound synthetic handoffs."""

from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import SecretStr

from nutricart.agent.attention import review_flags
from nutricart.config import load_settings
from nutricart.domain.errors import InvalidInput
from nutricart.domain.models import (
    AddExclusion,
    CartLine,
    LockRecipe,
    Relax,
    SessionView,
    SwapRecipe,
)
from nutricart.ports.cart import CartAccount
from nutricart.service import NutriCartService
from tests.conftest import PROJECT_ROOT


@pytest.fixture
def ux_service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> NutriCartService:
    monkeypatch.setenv("NUTRICART_PATHS__TRACES_DIR", str(tmp_path / "traces"))
    settings = load_settings(root=PROJECT_ROOT, mode="offline", use_env_file=False)
    return NutriCartService(settings)


def start(service: NutriCartService) -> SessionView:
    note = next(n.note for n in service.example_notes() if n.id == "dev-001")
    result, view = service.start_session(note)
    assert result.status == "ok"
    assert view is not None
    return view


def approve(service: NutriCartService, view: SessionView) -> SessionView:
    for flag in view.flags:
        service.mark_reviewed(view.id, flag.day, flag.slot, expected_version=view.current.number)
    return service.approve(view.id, expected_version=view.current.number)


def test_approval_requires_all_current_findings(ux_service: NutriCartService) -> None:
    view = start(ux_service)
    if view.flags:
        with pytest.raises(InvalidInput, match="Review is not complete"):
            ux_service.approve(view.id)
    approved = approve(ux_service, view)
    assert approved.approved
    ux_service.apply(view.id, Relax(restriction="exclusion", target="spinach"))
    with pytest.raises(InvalidInput):
        ux_service.session_csv(view.id)
    with pytest.raises(InvalidInput):
        ux_service.approve(view.id)


def test_all_flags_survive_the_presentation_limit(ux_service: NutriCartService) -> None:
    view = start(ux_service)
    result = view.current.result
    assert result.plan is not None
    large = result.plan.model_copy(
        update={
            "slots": tuple(m.model_copy(update={"scale": Decimal(3)}) for m in result.plan.slots)
        }
    )
    flags = review_flags(
        result.model_copy(update={"plan": large}), ux_service.recipes, ux_service.settings, ()
    )
    assert len(flags) == len(large.slots)
    assert len(flags) > ux_service.settings.review.max_flagged


def test_recipe_changes_invalidate_review_and_stale_actions(ux_service: NutriCartService) -> None:
    view = approve(ux_service, start(ux_service))
    changed = ux_service.apply(
        view.id, SwapRecipe(day=1, slot="dinner"), expected_version=view.current.number
    ).session
    assert not changed.approved
    assert all(not flag.reviewed for flag in changed.flags)
    with pytest.raises(InvalidInput, match="plan changed"):
        ux_service.approve(view.id, expected_version=view.current.number)
    with pytest.raises(InvalidInput, match="plan changed"):
        ux_service.mark_reviewed(view.id, 1, "dinner", expected_version=view.current.number)
    with pytest.raises(InvalidInput):
        ux_service.printable(view.id, expected_version=changed.current.number)


def test_pending_confirmations_cannot_apply_to_changed_content(
    ux_service: NutriCartService,
) -> None:
    view = start(ux_service)
    pending = ux_service.apply(view.id, Relax(restriction="exclusion", target="spinach")).session
    assert pending.pending
    changed = ux_service.apply(view.id, SwapRecipe(day=1, slot="dinner")).session
    assert not changed.pending
    with pytest.raises(InvalidInput):
        ux_service.resolve(
            view.id, pending.pending[0].id, confirm=True, expected_version=view.current.number
        )


def test_owned_quantity_changes_purchases_not_meals(ux_service: NutriCartService) -> None:
    view = start(ux_service)
    line = ux_service.purchase_lines(view.id)[0]
    changed = ux_service.set_owned(
        view.id, line.item.name, line.item.quantity, expected_version=view.current.number
    )
    purchase = next(r for r in ux_service.purchase_lines(view.id) if r.item.name == line.item.name)
    assert purchase.remaining == 0
    assert purchase.packages == 0
    assert purchase.cost == 0
    assert changed.current.result.plan == view.current.result.plan
    assert changed.current.result.shopping_list == view.current.result.shopping_list
    assert not changed.approved
    summary = ux_service.purchase_summary(view.id)
    assert summary.lines == ux_service.purchase_lines(view.id)
    assert summary.unpriced >= 0
    with pytest.raises(InvalidInput):
        ux_service.set_owned(
            view.id, line.item.name, Decimal("NaN"), expected_version=changed.current.number
        )
    with pytest.raises(InvalidInput):
        ux_service.set_owned(
            view.id, line.item.name, Decimal(-1), expected_version=changed.current.number
        )


def test_pantry_and_verification_are_isolated_per_session(ux_service: NutriCartService) -> None:
    first, second = start(ux_service), start(ux_service)
    row = ux_service.purchase_lines(first.id)[0]
    updated = ux_service.set_owned(
        first.id, row.item.name, row.item.quantity / 2, expected_version=first.current.number
    )
    assert row.product_id
    verified = ux_service.verify_product(
        first.id, row.product_id, verified=True, expected_version=updated.current.number
    )
    assert row.product_id in verified.verified_products
    untouched = ux_service.session(second.id)
    assert not untouched.owned
    assert not untouched.verified_products
    changed = ux_service.apply(first.id, AddExclusion(food="salmon")).session
    assert not changed.verified_products


def test_unlock_and_restore_append_checked_versions(ux_service: NutriCartService) -> None:
    view = start(ux_service)
    locked = ux_service.apply(view.id, LockRecipe(day=1, slot="dinner")).session
    unlocked = ux_service.unlock(view.id, 1, "dinner", expected_version=locked.current.number)
    assert not unlocked.locked
    assert unlocked.current.result.plan == view.current.result.plan
    changed = ux_service.apply(view.id, SwapRecipe(day=1, slot="dinner")).session
    restored = ux_service.restore(view.id, 1, expected_version=changed.current.number)
    assert restored.current.number == changed.current.number + 1
    assert restored.current.result.status == "ok"
    assert not restored.approved
    assert restored.current.result.plan == view.current.result.plan


def test_restore_cannot_remove_current_exclusions(ux_service: NutriCartService) -> None:
    view = start(ux_service)
    changed = ux_service.apply(view.id, AddExclusion(food="salmon")).session
    restored = ux_service.restore(view.id, 1, expected_version=changed.current.number)
    assert restored.current.result.profile == changed.current.result.profile
    assert restored.current.result.status == "ok"


def test_printable_requires_approval_and_does_not_include_intake_or_store_copy(
    ux_service: NutriCartService,
) -> None:
    view = start(ux_service)
    with pytest.raises(InvalidInput):
        ux_service.printable(view.id, expected_version=view.current.number)
    view = approve(ux_service, view)
    document = ux_service.printable(view.id, expected_version=view.current.number)
    assert "approved version 1" in document
    assert view.note is not None
    assert view.note not in document
    assert "label" in document
    assert "Not verified" in document
    assert view.current.result.commerce is not None
    assert all(
        m.description not in document for m in view.current.result.commerce.matches if m.description
    )
    assert "@media print" in document


def test_unknown_store_failure_preserves_current_version(ux_service: NutriCartService) -> None:
    view = start(ux_service)
    with pytest.raises(InvalidInput):
        ux_service.select_store(
            view.id, "not-a-supported-store", expected_version=view.current.number
        )
    assert ux_service.session(view.id).current == view.current


def test_nutrition_comparison_labels_unset_macros(ux_service: NutriCartService) -> None:
    view = start(ux_service)
    rows = ux_service.nutrition_comparison(view.current.result)
    assert len(rows) == 10
    assert all("per person" in row["Scope"] for row in rows)
    assert all(row["Target"] == "Not set" for row in rows[-3:])


def test_partial_ownership_is_subtracted_before_package_rounding(
    ux_service: NutriCartService,
) -> None:
    from nutricart.domain.models import ProductMatch, ShoppingItem, ShoppingList
    from nutricart.shopping.review import purchases

    view = start(ux_service)
    result = view.current.result
    assert result.commerce is not None
    item = ShoppingItem(name="rice", quantity=Decimal(12), unit="oz")
    match = ProductMatch(
        item=item, matched=True, product_id="test-rice", size="8 oz", packages=2, price=Decimal(3)
    )
    result = result.model_copy(
        update={
            "shopping_list": ShoppingList(items=(item,)),
            "commerce": result.commerce.model_copy(update={"matches": (match,)}),
        }
    )
    view = view.model_copy(
        update={
            "versions": (view.current.model_copy(update={"result": result}),),
            "owned": {"rice": Decimal(4)},
        }
    )
    [line] = purchases(view)
    assert line.remaining == 8
    assert line.packages == 1
    assert line.cost == 3


def test_csv_binds_version_and_label_review_even_without_pantry_edits(
    ux_service: NutriCartService,
) -> None:
    import csv
    import io

    view = approve(ux_service, start(ux_service))
    records = list(csv.DictReader(io.StringIO(ux_service.session_csv(view.id))))
    assert records
    assert all(row["version"] == str(view.current.number) for row in records)
    assert all(row["label_review"] == "Not verified" for row in records)


def test_failed_candidate_does_not_evict_active_session_at_capacity_one(
    ux_service: NutriCartService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from nutricart.agent.session import SessionStore

    monkeypatch.setattr(ux_service, "_sessions", SessionStore(capacity=1))
    view = start(ux_service)
    conflict = next(s for s in ux_service.scenarios() if s.id == "conflict")
    assert conflict.note is not None
    profile = ux_service.parse_intake(conflict.note)
    candidate = ux_service.plan_confirmed(profile)
    assert candidate.status != "ok"
    assert ux_service.session(view.id).current == view.current


def test_store_selection_stays_with_its_session_and_revision(
    ux_service: NutriCartService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from opentelemetry.trace import Tracer

    from nutricart.domain.models import ProductSearchResult, StoreLocationId, StoreProduct
    from nutricart.shopping.match import ProductMatcher

    first, second = start(ux_service), start(ux_service)
    settings = ux_service.settings.model_copy(update={"mode": "live"})
    monkeypatch.setattr(ux_service, "_settings", settings)
    searched: list[str | None] = []

    class Store:
        @property
        def name(self) -> str:
            return "synthetic-store"

        def search(
            self,
            term: str,
            *,
            location_id: StoreLocationId | None,
            limit: int,
        ) -> ProductSearchResult:
            searched.append(location_id)
            return ProductSearchResult(
                term=term,
                products=(
                    StoreProduct(
                        product_id=f"item-{location_id}",
                        description=term,
                        size="16 oz",
                        price=Decimal(location_id or "1"),
                    ),
                ),
            )

    def matcher(tracer: Tracer | None, *, location_id: str | None = None) -> ProductMatcher:
        return ProductMatcher(
            Store(), settings.commerce.model_copy(update={"location_id": location_id})
        )

    monkeypatch.setattr(ux_service, "_matcher", matcher)
    selected = ux_service.select_store(first.id, "2", expected_version=first.current.number)
    assert selected.store_id == "2"
    assert set(searched) == {"2"}
    assert ux_service.session(second.id).store_id is None
    assert ux_service.session(second.id).current == second.current
    searched.clear()
    revised = ux_service.apply(first.id, SwapRecipe(day=1, slot="dinner")).session
    assert revised.store_id == "2"
    assert searched
    assert set(searched) == {"2"}
    assert revised.current.result.commerce is not None
    assert all(m.price == 2 for m in revised.current.result.commerce.matches if m.matched)


class _RecordingCart:
    """A store cart that records every add, to check what the service sends."""

    name = "recording"
    simulated = False
    cart_url = "https://store.example/cart"

    def __init__(self) -> None:
        self.adds: list[tuple[CartLine, ...]] = []

    def authorization_url(self, state: str) -> str | None:
        return f"https://store.example/sign-in?state={state}"

    def connect(self, code: str) -> CartAccount:
        return CartAccount(refresh_token=SecretStr(f"refresh-{code}"))

    def add(self, account: CartAccount, lines: tuple[CartLine, ...]) -> CartAccount:
        self.adds.append(lines)
        return account


@pytest.fixture
def cart_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[NutriCartService, _RecordingCart]:
    monkeypatch.setenv("NUTRICART_PATHS__TRACES_DIR", str(tmp_path / "traces"))
    settings = load_settings(root=PROJECT_ROOT, mode="offline", use_env_file=False)
    store = _RecordingCart()
    return NutriCartService(settings, cart=store), store


def test_cart_requires_approval_and_sends_each_version_once(
    cart_service: tuple[NutriCartService, _RecordingCart],
) -> None:
    service, store = cart_service
    view = start(service)
    account = service.connect_cart("code-1")
    with pytest.raises(InvalidInput, match="Approve the plan"):
        service.send_to_cart(view.id, account, expected_version=view.current.number)
    assert store.adds == []
    view = approve(service, view)
    receipt, _ = service.send_to_cart(view.id, account, expected_version=view.current.number)
    expected = tuple(
        (row.product_id, row.packages)
        for row in service.purchase_lines(view.id)
        if row.product_id and row.packages
    )
    assert tuple((line.product_id, line.quantity) for line in receipt.lines) == expected
    assert store.adds == [receipt.lines]
    assert receipt.version == view.current.number
    assert not receipt.simulated
    with pytest.raises(InvalidInput, match="already in the cart"):
        service.send_to_cart(view.id, account, expected_version=view.current.number)
    assert len(store.adds) == 1


def test_cart_skips_owned_items_and_refuses_a_stale_version(
    cart_service: tuple[NutriCartService, _RecordingCart],
) -> None:
    service, store = cart_service
    view = start(service)
    line = next(r for r in service.purchase_lines(view.id) if r.product_id)
    view = service.set_owned(
        view.id, line.item.name, line.item.quantity, expected_version=view.current.number
    )
    view = approve(service, view)
    owned = next(r for r in service.purchase_lines(view.id) if r.item.name == line.item.name)
    assert owned.packages == 0
    account = service.connect_cart("code-1")
    with pytest.raises(InvalidInput, match="plan changed"):
        service.send_to_cart(view.id, account, expected_version=view.current.number - 1)
    assert store.adds == []
    receipt, _ = service.send_to_cart(view.id, account, expected_version=view.current.number)
    sent = len(receipt.lines)
    to_buy = sum(1 for r in service.purchase_lines(view.id) if r.product_id and r.packages)
    assert sent == to_buy


def test_offline_mode_simulates_the_cart(ux_service: NutriCartService) -> None:
    view = approve(ux_service, start(ux_service))
    assert ux_service.cart_authorization_url("state") is None
    account = ux_service.connect_cart("offline")
    receipt, _ = ux_service.send_to_cart(view.id, account, expected_version=view.current.number)
    assert receipt.simulated
    assert receipt.cart_url is None
    assert len(receipt.lines) >= 1
