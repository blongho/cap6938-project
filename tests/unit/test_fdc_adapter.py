# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The FoodData Central adapter reads searches and foods, and maps every failure to a type."""

import json
from collections.abc import Callable
from decimal import Decimal

import httpx
import pytest
from pydantic import SecretStr

from nutricart.adapters.http import build_client
from nutricart.adapters.nutrients.fdc import FdcSource
from nutricart.config import Settings
from nutricart.domain import errors
from nutricart.registry import create_nutrient_source, nutrient_source_names

FAKE_KEY = "fdc_test_value_not_a_real_key_0001"
BASE_URL = "https://api.nal.usda.gov/fdc/v1"
Handler = Callable[[httpx.Request], httpx.Response]


def source(settings: Settings, handler: Handler, *, key: str | None = FAKE_KEY) -> FdcSource:
    client = build_client(
        BASE_URL,
        allowed_hosts=settings.http.allowed_hosts,
        timeout_s=1.0,
        setting="fdc.base_url",
        transport=httpx.MockTransport(handler),
    )
    return FdcSource(client, api_key=SecretStr(key) if key else None)


def nutrient(number: str, amount: float) -> dict[str, object]:
    return {"type": "FoodNutrient", "nutrient": {"id": 1, "number": number}, "amount": amount}


def food_body(**changes: object) -> dict[str, object]:
    body: dict[str, object] = {
        "fdcId": 171688,
        "description": "Apples, raw, with skin",
        "dataType": "SR Legacy",
        "foodNutrients": [
            nutrient("208", 52.0),
            nutrient("203", 0.26),
            nutrient("204", 0.17),
            nutrient("205", 13.81),
        ],
        "foodPortions": [
            {
                "amount": 1.0,
                "gramWeight": 182.0,
                "modifier": 'medium (3" dia)',
                "measureUnit": {"name": "undetermined"},
            }
        ],
    }
    return body | changes


def test_search_sends_the_key_in_a_header_and_keeps_supported_types(settings: Settings) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "foods": [
                    {
                        "fdcId": 173800,
                        "description": " Chickpeas, canned ",
                        "dataType": "SR Legacy",
                    },
                    {"fdcId": 9, "description": "Chickpea snack", "dataType": "Experimental"},
                ]
            },
        )

    result = source(settings, handler).search("chickpea", limit=5, data_types=("SR Legacy",))

    assert [(c.fdc_id, c.description) for c in result.candidates] == [(173800, "Chickpeas, canned")]
    request = seen[0]
    assert request.headers["X-Api-Key"] == FAKE_KEY
    assert FAKE_KEY not in str(request.url)
    assert json.loads(request.content) == {
        "query": "chickpea",
        "dataType": ["SR Legacy"],
        "pageSize": 5,
    }


def test_nutrients_reads_values_per_100g_and_names_portions(settings: Settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/food/171688")
        return httpx.Response(200, json=food_body())

    food = source(settings, handler).nutrients(171688)

    assert food.per_100g is not None
    assert food.per_100g.kcal == Decimal("52.0")
    assert food.per_100g.carb_g == Decimal("13.81")
    assert [(p.unit, p.gram_weight) for p in food.portions] == [('medium (3" dia)', Decimal(182))]


def test_foundation_energy_and_fat_fall_back_to_other_methods(settings: Settings) -> None:
    body = food_body(
        dataType="Foundation",
        foodNutrients=[
            nutrient("957", 137.2),
            nutrient("958", 133.0),
            nutrient("203", 7.0),
            nutrient("298", 3.1),
            nutrient("205.2", 20.3),
        ],
        foodPortions=[{"amount": 0.5, "gramWeight": 60.0, "measureUnit": {"name": "cup"}}],
    )
    food = source(settings, lambda _: httpx.Response(200, json=body)).nutrients(1)

    assert food.per_100g is not None
    assert (food.per_100g.kcal, food.per_100g.fat_g) == (Decimal("133.0"), Decimal("3.1"))
    assert [(p.amount, p.unit) for p in food.portions] == [(Decimal("0.5"), "cup")]


def test_a_food_missing_a_macronutrient_is_an_answer_not_an_error(settings: Settings) -> None:
    body = food_body(foodNutrients=[nutrient("208", 10.0), nutrient("203", 1.0)])
    food = source(settings, lambda _: httpx.Response(200, json=body)).nutrients(1)
    assert food.per_100g is None


def test_portions_without_a_weight_or_a_name_are_dropped(settings: Settings) -> None:
    body = food_body(
        foodPortions=[
            {"amount": 1.0, "gramWeight": 0, "modifier": "cup"},
            {"amount": 1.0, "gramWeight": 10.0, "measureUnit": {"name": "undetermined"}},
            {"gramWeight": 30.0, "portionDescription": "1 slice"},
        ]
    )
    food = source(settings, lambda _: httpx.Response(200, json=body)).nutrients(1)
    assert [(p.amount, p.unit) for p in food.portions] == [(Decimal("1.0"), "slice")]


@pytest.mark.parametrize(
    ("status", "error_type", "retryable"),
    [
        (429, errors.ExternalRateLimited, True),
        (503, errors.ExternalUnavailable, True),
        (404, errors.ExternalServiceError, False),
        (403, errors.ExternalServiceError, False),
    ],
)
def test_http_failures_map_to_typed_errors(
    settings: Settings, status: int, error_type: type[errors.ExternalServiceError], retryable: bool
) -> None:
    fdc = source(settings, lambda _: httpx.Response(status, json={"error": "x"}))
    with pytest.raises(error_type) as caught:
        fdc.nutrients(1)
    assert caught.value.retryable is retryable
    assert caught.value.service == "nutrients"


def test_timeouts_connection_failures_and_bad_bodies_are_typed(settings: Settings) -> None:
    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    def refused(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    with pytest.raises(errors.ExternalTimeout):
        source(settings, timeout).search("x", limit=1, data_types=("SR Legacy",))
    with pytest.raises(errors.ExternalUnavailable):
        source(settings, refused).nutrients(1)
    with pytest.raises(errors.ExternalMalformedResponse):
        source(settings, lambda _: httpx.Response(200, text="<html>")).nutrients(1)
    with pytest.raises(errors.ExternalMalformedResponse):
        source(settings, lambda _: httpx.Response(200, json={"foods": "x"})).search(
            "x", limit=1, data_types=("SR Legacy",)
        )


def test_an_unsupported_data_type_is_refused(settings: Settings) -> None:
    body = food_body(dataType="Experimental")
    with pytest.raises(errors.ExternalServiceError) as caught:
        source(settings, lambda _: httpx.Response(200, json=body)).nutrients(1)
    assert caught.value.retryable is False


def test_a_call_without_a_key_is_a_configuration_error(settings: Settings) -> None:
    fdc = source(settings, lambda _: httpx.Response(200), key=None)
    with pytest.raises(errors.ConfigError) as caught:
        fdc.nutrients(1)
    assert "FDC_API_KEY" in caught.value.errors


def test_the_registry_builds_the_configured_source(settings: Settings) -> None:
    assert "fdc" in nutrient_source_names()
    assert create_nutrient_source(settings).name == "fdc"


def test_an_unknown_source_name_is_a_configuration_error(settings: Settings) -> None:
    changed = settings.model_copy(
        update={"nutrition": settings.nutrition.model_copy(update={"source": "nope"})}
    )
    with pytest.raises(errors.ConfigError) as caught:
        create_nutrient_source(changed)
    assert "nutrition.source" in caught.value.errors


def test_survey_portions_read_the_description_and_its_amount(settings: Settings) -> None:
    body = food_body(
        dataType="Survey (FNDDS)",
        foodPortions=[
            {"gramWeight": 168, "modifier": "10205", "portionDescription": "1 cup"},
            {"gramWeight": 84, "modifier": "10206", "portionDescription": "1/2 cup, packed"},
            {"gramWeight": 9, "modifier": "90000", "portionDescription": "Quantity not specified"},
        ],
    )
    food = source(settings, lambda _: httpx.Response(200, json=body)).nutrients(1)
    assert [(p.amount, p.unit) for p in food.portions] == [
        (Decimal("1.0"), "cup"),
        (Decimal("0.5"), "cup, packed"),
        (Decimal("1.0"), "Quantity not specified"),
    ]
