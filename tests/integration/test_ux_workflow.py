# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Review integrity, reversible edits and version-bound synthetic handoffs."""

from decimal import Decimal
from pathlib import Path

import pytest

from nutricart.agent.attention import review_flags
from nutricart.config import load_settings
from nutricart.domain.errors import InvalidInput
from nutricart.domain.models import AddExclusion, LockRecipe, Relax, SessionView, SwapRecipe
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
