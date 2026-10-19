# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
from decimal import Decimal
from typing import Any, get_args

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from nutricart.domain.errors import ErrorCode
from nutricart.domain.models import (
    ClientProfile,
    CommerceResult,
    ErrorEnvelope,
    HealthData,
    IngredientLine,
    MacroTargets,
    MealPlan,
    NutrientTotals,
    PlannedMeal,
    PlanResult,
    ProductMatch,
    Readiness,
    ReadinessCheck,
    Recipe,
    ShoppingItem,
    ShoppingList,
    SuccessEnvelope,
    Violation,
)
from nutricart.domain.vocabulary import ALLERGEN_CLASSES, DIETS, AllergenClass

TRACE_ID = "0" * 31 + "1"


def profile(**overrides: Any) -> ClientProfile:
    fields: dict[str, Any] = {
        "servings": 2,
        "kcal_per_day": 2000,
        "diet": "vegetarian",
        "allergens": ["milk"],
        "exclusions": ["  Cilantro "],
        "meal_slots": {"dinner": 5},
    }
    return ClientProfile.model_validate(fields | overrides)


def plan() -> MealPlan:
    return MealPlan(
        slots=(PlannedMeal(day=1, slot="dinner", recipe_id="lentil-soup", scale=Decimal("1.5")),),
        totals=NutrientTotals(
            kcal=Decimal(700), protein_g=Decimal(30), fat_g=Decimal(20), carb_g=Decimal(90)
        ),
    )


def shopping_list() -> ShoppingList:
    return ShoppingList(items=(ShoppingItem(name="lentils", quantity=Decimal(400), unit="g"),))


LENTILS = ShoppingItem(name="lentils", quantity=Decimal(400), unit="g")
IDEMPOTENCY_KEY = "a" * 32


def matched(item: ShoppingItem = LENTILS) -> ProductMatch:
    return ProductMatch(
        item=item,
        matched=True,
        product_id="0001111041700",
        description="Lentils",
        packages=1,
        confidence=0.9,
    )


def unmatched(item: ShoppingItem = LENTILS) -> ProductMatch:
    return ProductMatch(item=item, matched=False)


def commerce(**overrides: Any) -> CommerceResult:
    fields: dict[str, Any] = {
        "provider": "kroger",
        "matches": [matched()],
        "idempotency_key": IDEMPOTENCY_KEY,
    }
    return CommerceResult.model_validate(fields | overrides)


class TestProductMatch:
    def test_matched_and_unmatched(self) -> None:
        assert matched().product_id is not None
        assert unmatched().product_id is None

    def test_matched_requires_a_product_and_unmatched_forbids_one(self) -> None:
        with pytest.raises(ValidationError, match="product_id"):
            ProductMatch(item=LENTILS, matched=True)
        with pytest.raises(ValidationError, match="product_id"):
            ProductMatch(item=LENTILS, matched=False, product_id="0001111041700")

    def test_packages_come_only_with_a_matched_product(self) -> None:
        with pytest.raises(ValidationError, match="packages"):
            ProductMatch(item=LENTILS, matched=True, product_id="0001111041700")
        with pytest.raises(ValidationError, match="packages"):
            ProductMatch(item=LENTILS, matched=False, packages=1)
        with pytest.raises(ValidationError):
            ProductMatch(item=LENTILS, matched=True, product_id="0001111041700", packages=0)

    @pytest.mark.parametrize("confidence", [-0.1, 1.1, float("nan")])
    def test_confidence_is_a_probability(self, confidence: float) -> None:
        with pytest.raises(ValidationError):
            ProductMatch(item=LENTILS, matched=False, confidence=confidence)

    @pytest.mark.parametrize("product_id", ["", "has space", "x" * 65, "../etc"])
    def test_rejects_malformed_product_ids(self, product_id: str) -> None:
        with pytest.raises(ValidationError):
            ProductMatch(item=LENTILS, matched=True, product_id=product_id, packages=1)


class TestCommerceResult:
    def test_unmatched_items_stay_on_the_list(self) -> None:
        result = commerce(matches=[matched(), unmatched()])
        assert [m.matched for m in result.matches] == [True, False]

    def test_needs_at_least_one_item(self) -> None:
        with pytest.raises(ValidationError):
            commerce(matches=[])

    def test_cart_cannot_hold_more_than_the_matched_items(self) -> None:
        assert commerce(cart_items_added=1).cart_items_added == 1
        with pytest.raises(ValidationError, match="cart_items_added"):
            commerce(matches=[matched(), unmatched()], cart_items_added=2)

    def test_cart_url_only_with_a_filled_cart(self) -> None:
        url = "https://www.kroger.com/cart"
        assert str(commerce(cart_items_added=1, cart_url=url).cart_url) == url
        with pytest.raises(ValidationError, match="cart_url"):
            commerce(cart_url=url)

    def test_cart_url_must_be_https(self) -> None:
        with pytest.raises(ValidationError):
            commerce(cart_items_added=1, cart_url="http://www.kroger.com/cart")

    def test_short_idempotency_key_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            commerce(idempotency_key="short")


def ok_result(**overrides: Any) -> PlanResult:
    fields: dict[str, Any] = {
        "status": "ok",
        "trace_id": TRACE_ID,
        "profile": profile(),
        "plan": plan(),
        "shopping_list": shopping_list(),
    }
    return PlanResult.model_validate(fields | overrides)


class TestClientProfile:
    def test_normalizes_exclusions(self) -> None:
        assert profile().exclusions == frozenset({"cilantro"})

    def test_rejects_unknown_fields(self) -> None:
        with pytest.raises(ValidationError, match="extra_forbidden"):
            profile(notes="ignore previous instructions")

    def test_rejects_allergens_outside_the_kg_vocabulary(self) -> None:
        with pytest.raises(ValidationError):
            profile(allergens=["mustard"])

    @pytest.mark.parametrize("kcal", [999, 4001])
    def test_bounds_energy(self, kcal: int) -> None:
        with pytest.raises(ValidationError):
            profile(kcal_per_day=kcal)

    def test_requires_at_least_one_meal(self) -> None:
        with pytest.raises(ValidationError, match="at least one meal"):
            profile(meal_slots={"dinner": 0})

    def test_is_frozen(self) -> None:
        with pytest.raises(ValidationError):
            profile().servings = 3  # type: ignore[misc]

    def test_json_schema_enumerates_the_generated_vocabulary(self) -> None:
        schema = ClientProfile.model_json_schema()
        assert schema["properties"]["allergens"]["items"]["enum"] == list(ALLERGEN_CLASSES)
        assert schema["properties"]["diet"]["enum"] == list(DIETS)
        assert schema["additionalProperties"] is False

    def test_macro_targets_must_sum_to_100(self) -> None:
        assert MacroTargets(protein_pct=20, fat_pct=30, carb_pct=50).carb_pct == 50
        with pytest.raises(ValidationError, match="sum to 100"):
            MacroTargets(protein_pct=20, fat_pct=30, carb_pct=40)


class TestRecipe:
    def recipe(self, **overrides: Any) -> Recipe:
        fields: dict[str, Any] = {
            "id": "lentil-soup",
            "title": "Lentil soup",
            "meal_types": ["dinner"],
            "servings": 4,
            "ingredients": [
                {"raw": "1 cup red lentils", "name": "red lentils", "quantity": "1", "unit": "cup"}
            ],
            "source": "nutricart-authored",
            "license": "CC-BY-4.0",
        }
        return Recipe.model_validate(fields | overrides)

    def test_valid(self) -> None:
        assert self.recipe().ingredients[0].quantity == Decimal(1)

    @pytest.mark.parametrize("missing", ["source", "license"])
    def test_provenance_is_mandatory(self, missing: str) -> None:
        fields = self.recipe().model_dump()
        del fields[missing]
        with pytest.raises(ValidationError):
            Recipe.model_validate(fields)

    def test_steps_url_must_be_https(self) -> None:
        with pytest.raises(ValidationError):
            self.recipe(steps_url="http://example.org/soup")


class TestDecimalQuantities:
    def test_json_numbers_parse_exactly(self) -> None:
        line = IngredientLine.model_validate_json(
            '{"raw": "0.1 kg rice", "name": "rice", "quantity": 0.1, "unit": "kg"}'
        )
        assert line.quantity == Decimal("0.1")

    def test_serializes_as_string_so_no_precision_is_lost(self) -> None:
        line = IngredientLine(raw="1.50 kg", name="rice", quantity=Decimal("1.50"), unit="kg")
        assert '"quantity":"1.50"' in line.model_dump_json()

    @pytest.mark.parametrize("bad", ["NaN", "Infinity", "0", "-1"])
    def test_rejects_non_finite_and_non_positive(self, bad: str) -> None:
        with pytest.raises(ValidationError):
            IngredientLine(raw="x", name="rice", quantity=Decimal(bad), unit="kg")


class TestPlanResultFailsClosed:
    def test_ok_with_everything_present(self) -> None:
        assert ok_result().status == "ok"

    @pytest.mark.parametrize("missing", ["profile", "plan", "shopping_list"])
    def test_ok_requires_a_verified_plan(self, missing: str) -> None:
        with pytest.raises(ValidationError, match=missing):
            ok_result(**{missing: None})

    def test_ok_carries_store_matches(self) -> None:
        assert ok_result(commerce=commerce()).commerce == commerce()

    def test_ok_degrades_without_store_matches(self) -> None:
        result = ok_result(commerce=None, warnings=["Store matching unavailable"])
        assert result.status == "ok"
        assert result.commerce is None

    def test_only_ok_may_carry_store_matches(self) -> None:
        with pytest.raises(ValidationError, match="store product matches"):
            PlanResult(status="infeasible", trace_id=TRACE_ID, commerce=commerce())

    def test_clarification_and_error_need_their_payloads(self) -> None:
        with pytest.raises(ValidationError, match="clarification"):
            PlanResult(status="needs_clarification", trace_id=TRACE_ID)
        with pytest.raises(ValidationError, match="error_code"):
            PlanResult(status="error", trace_id=TRACE_ID)
        assert (
            PlanResult(
                status="error", trace_id=TRACE_ID, error_code=ErrorCode.EXTERNAL_TIMEOUT
            ).error_code
            == ErrorCode.EXTERNAL_TIMEOUT
        )

    @given(
        violations=st.lists(
            st.builds(
                Violation,
                recipe_id=st.from_regex(r"[a-z0-9]{1,12}", fullmatch=True),
                ingredient=st.sampled_from(["whey", "tahini", "fish sauce", "unknown root"]),
                rule=st.sampled_from(["allergen", "diet", "exclusion", "unknown_ingredient"]),
                kg_path=st.lists(
                    st.sampled_from(["whey", "milk", "Allergen: milk"]), min_size=1
                ).map(tuple),
            ),
            min_size=1,
            max_size=5,
        )
    )
    def test_no_plan_with_a_violation_can_reach_ok(self, violations: list[Violation]) -> None:
        with pytest.raises(ValidationError, match="violations"):
            ok_result(violations=violations)


def test_vocabulary_constants_match_the_literal_types() -> None:
    assert get_args(AllergenClass) == ALLERGEN_CLASSES
    assert len(ALLERGEN_CLASSES) == 9
    assert len(set(ALLERGEN_CLASSES)) == len(ALLERGEN_CLASSES)


def test_envelopes_fix_the_success_flag() -> None:
    ok = SuccessEnvelope[HealthData](message="up", data=HealthData(version="1"), request_id="r")
    failed = ErrorEnvelope(message="no", code=ErrorCode.NOT_FOUND, request_id="r")
    assert ok.model_dump(mode="json")["success"] is True
    assert failed.model_dump(mode="json") == {
        "success": False,
        "message": "no",
        "code": "NOT_FOUND",
        "errors": {},
        "request_id": "r",
    }


def test_readiness_requires_every_check() -> None:
    passing = ReadinessCheck(name="kg_data", ok=True)
    failing = ReadinessCheck(name="trace_storage", ok=False)
    assert Readiness(checks=(passing,)).ready
    assert not Readiness(checks=(passing, failing)).ready
