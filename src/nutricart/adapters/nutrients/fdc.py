# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""USDA FoodData Central: food search, and nutrients with household portions per food.

As with every adapter, retry, caching, rate limiting, fault injection and tracing come from
the middleware chain. The API key travels in the ``X-Api-Key`` header, never in the URL, so it
cannot reach a log line, a trace or a recorded fixture.

FoodData Central data is U.S. public domain, so recorded responses may be committed.
"""

import logging
import re
from collections.abc import Sequence
from decimal import Decimal
from typing import Final, get_args

import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError

from nutricart.adapters.http import build_client
from nutricart.config import Settings
from nutricart.domain.errors import (
    ConfigError,
    ExternalMalformedResponse,
    ExternalRateLimited,
    ExternalServiceError,
    ExternalTimeout,
    ExternalUnavailable,
)
from nutricart.domain.models import (
    FdcDataType,
    FoodCandidate,
    FoodNutrients,
    FoodPortion,
    FoodSearchResult,
    NutrientTotals,
)

_log = logging.getLogger(__name__)

_SERVICE: Final = "nutrients"
_DESCRIPTION_MAX: Final = 200
_UNDETERMINED: Final = "undetermined"
# A leading amount in a survey portion's description, such as "1 cup" or "1/2 cup".
_LEADING_AMOUNT: Final = re.compile(r"^\s*(\d+(?:\.\d+)?)(?:/(\d+))?\s+(.+)$")
# Nutrient numbers, most preferred first. Foundation foods report energy as Atwater
# factors (958 specific, 957 general) instead of 208, and some report fat or carbohydrate
# by another method.
_ENERGY: Final = ("208", "958", "957")
_PROTEIN: Final = ("203",)
_FAT: Final = ("204", "298")
_CARB: Final = ("205", "205.2")
_NO_KEY = "The configuration is invalid. Each entry in errors names a field or file."
_REFUSED = "FoodData Central refused the request."
_NOT_FOUND = "FoodData Central has no food with that id."
_UNSUPPORTED = "NutriCart does not use this FoodData Central data type."


class _Reply(BaseModel):
    """Only the fields NutriCart reads; FoodData Central adds fields over time."""

    model_config = ConfigDict(extra="ignore", frozen=True)


class _Hit(_Reply):
    fdcId: int = Field(gt=0)  # noqa: N815 - the API's field name
    description: str = Field(min_length=1)
    dataType: str  # noqa: N815


class _Search(_Reply):
    foods: tuple[_Hit, ...] = ()


class _NutrientId(_Reply):
    number: str


class _FoodNutrient(_Reply):
    nutrient: _NutrientId
    amount: float | None = None


class _MeasureUnit(_Reply):
    name: str | None = None


class _Portion(_Reply):
    amount: float | None = None
    gramWeight: float | None = None  # noqa: N815
    modifier: str | None = None
    portionDescription: str | None = None  # noqa: N815
    measureUnit: _MeasureUnit | None = None  # noqa: N815


class _Food(_Reply):
    fdcId: int = Field(gt=0)  # noqa: N815
    description: str = Field(min_length=1)
    dataType: str  # noqa: N815
    foodNutrients: tuple[_FoodNutrient, ...] = ()  # noqa: N815
    foodPortions: tuple[_Portion, ...] = ()  # noqa: N815


class FdcSource:
    """Calls FoodData Central's ``/foods/search`` and ``/food/{fdcId}`` endpoints."""

    def __init__(self, client: httpx.Client, *, api_key: SecretStr | None) -> None:
        """Create the adapter.

        Args:
            client: A client from :func:`nutricart.adapters.http.build_client`.
            api_key: ``None`` in offline mode, where the adapter is never reached; a call
                without a key fails with a configuration error.
        """
        self._client = client
        self._api_key = api_key

    @property
    def name(self) -> str:
        """Registry name."""
        return "fdc"

    def search(
        self, query: str, *, limit: int, data_types: Sequence[FdcDataType]
    ) -> FoodSearchResult:
        """Search foods of the given data types, in FoodData Central's relevance order.

        Raises:
            ExternalServiceError: As described for :meth:`nutrients`.
        """
        response = self._send(
            "POST",
            "foods/search",
            json={"query": query, "dataType": list(data_types), "pageSize": limit},
        )
        try:
            hits = _Search.model_validate_json(response.content).foods
        except ValidationError as exc:
            raise ExternalMalformedResponse(_SERVICE) from exc
        known = set(get_args(FdcDataType))
        return FoodSearchResult(
            query=query,
            candidates=tuple(
                FoodCandidate(
                    fdc_id=hit.fdcId,
                    description=hit.description.strip()[:_DESCRIPTION_MAX],
                    data_type=hit.dataType,  # type: ignore[arg-type]  # checked just above
                )
                for hit in hits
                if hit.dataType in known
            ),
        )

    def nutrients(self, fdc_id: int) -> FoodNutrients:
        """Return energy and macronutrients per 100 g, and the household portions.

        A food that lacks energy or a macronutrient comes back with ``per_100g`` set to
        ``None``.

        Raises:
            ExternalTimeout: No reply within the timeout.
            ExternalRateLimited: HTTP 429.
            ExternalUnavailable: HTTP 5xx or a connection failure.
            ExternalMalformedResponse: The reply could not be read.
            ExternalServiceError: The food does not exist, its data type is not supported,
                or the key was refused. Not retried: asking again cannot change it.
            ConfigError: No API key is configured.
        """
        response = self._send("GET", f"food/{fdc_id}", params={"format": "full"})
        try:
            food = _Food.model_validate_json(response.content)
        except ValidationError as exc:
            raise ExternalMalformedResponse(_SERVICE) from exc
        if food.dataType not in get_args(FdcDataType):
            raise ExternalServiceError(_SERVICE, _UNSUPPORTED)
        amounts: dict[str, float] = {}
        for item in food.foodNutrients:
            if item.amount is not None and item.amount >= 0:
                amounts.setdefault(item.nutrient.number, item.amount)
        values = [_first(amounts, numbers) for numbers in (_ENERGY, _PROTEIN, _FAT, _CARB)]
        kcal, protein, fat, carb = values
        per_100g = (
            NutrientTotals(kcal=kcal, protein_g=protein, fat_g=fat, carb_g=carb)
            if kcal is not None and protein is not None and fat is not None and carb is not None
            else None
        )
        return FoodNutrients(
            fdc_id=food.fdcId,
            description=food.description.strip()[:_DESCRIPTION_MAX],
            data_type=food.dataType,  # type: ignore[arg-type]  # checked above
            per_100g=per_100g,
            portions=tuple(
                portion for item in food.foodPortions if (portion := _portion(item)) is not None
            ),
        )

    def _send(self, method: str, path: str, **kwargs: object) -> httpx.Response:
        if self._api_key is None:
            raise ConfigError(_NO_KEY, errors={"FDC_API_KEY": ["Set it to call FoodData Central."]})
        try:
            response = self._client.request(
                method,
                path,
                headers={"X-Api-Key": self._api_key.get_secret_value()},
                **kwargs,  # type: ignore[arg-type]
            )
        except httpx.TimeoutException as exc:
            raise ExternalTimeout(_SERVICE) from exc
        except httpx.HTTPError as exc:
            raise ExternalUnavailable(_SERVICE) from exc
        _raise_for_status(response)
        return response


def create(settings: Settings) -> FdcSource:
    """Registry factory: build the adapter from settings."""
    client = build_client(
        str(settings.fdc.base_url),
        allowed_hosts=settings.http.allowed_hosts,
        timeout_s=settings.fdc.timeout_s,
        setting="fdc.base_url",
    )
    return FdcSource(client, api_key=settings.secret("FDC_API_KEY"))


def _first(amounts: dict[str, float], numbers: tuple[str, ...]) -> Decimal | None:
    for number in numbers:
        if number in amounts:
            # Through str, so 13.81 stays 13.81 instead of its binary approximation.
            return Decimal(str(amounts[number]))
    return None


def _portion(item: _Portion) -> FoodPortion | None:
    """A portion with a usable name and weight, or ``None``.

    SR Legacy names the measure in ``modifier`` ("medium (3-inch dia)") with an undetermined
    unit. Foundation names it in ``measureUnit`` ("cup"), sometimes refined by ``modifier``.
    Survey (FNDDS) foods put a numeric code in ``modifier`` and the measure, with its amount,
    in ``portionDescription`` ("1 cup").
    """
    weight = item.gramWeight
    amount = item.amount if item.amount is not None else 1.0
    if weight is None or weight <= 0 or amount <= 0:
        return None
    unit_name = item.measureUnit.name if item.measureUnit is not None else None
    modifier = item.modifier if item.modifier and not item.modifier.strip().isdigit() else None
    description = None if modifier else item.portionDescription
    if description and (match := _LEADING_AMOUNT.match(description)):
        numerator, denominator, description = match.groups()
        amount = float(numerator) / float(denominator or 1)
    parts = [
        part.strip()
        for part in (
            unit_name if unit_name and unit_name.lower() != _UNDETERMINED else None,
            modifier,
            description,
        )
        if part and part.strip()
    ]
    if not parts:
        return None
    return FoodPortion(
        amount=Decimal(str(amount)),
        unit=" ".join(parts)[:_DESCRIPTION_MAX],
        gram_weight=Decimal(str(weight)),
    )


def _raise_for_status(response: httpx.Response) -> None:
    status = response.status_code
    if status < 400:
        return
    _log.warning("nutrients.http_error", extra={"fields": {"status": status}})
    if status == 429:
        raise ExternalRateLimited(_SERVICE, retry_after_s=_retry_after(response))
    if status >= 500:
        raise ExternalUnavailable(_SERVICE)
    if status == 404:
        raise ExternalServiceError(_SERVICE, _NOT_FOUND)
    raise ExternalServiceError(_SERVICE, _REFUSED)


def _retry_after(response: httpx.Response) -> float | None:
    try:
        seconds = float(response.headers.get("retry-after", ""))
    except ValueError:
        return None
    return seconds if seconds >= 0 else None
