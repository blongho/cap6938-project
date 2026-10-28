# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The nutrient table links and weighs every library ingredient, or names each gap."""

from decimal import Decimal
from pathlib import Path

import pytest

from nutricart.config import NutritionSettings, Settings
from nutricart.domain.errors import ConfigError
from nutricart.domain.models import IngredientLine, Recipe
from nutricart.kg.loader import KnowledgeGraph, load_knowledge_graph
from nutricart.nutrition.table import (
    LinkOverride,
    Overrides,
    PortionOverride,
    build_nutrition_table,
    load_nutrition_table,
    load_overrides,
    render_nutrition_table,
    units_by_ingredient,
)
from tests.support import ScriptedNutrients, food, hits


@pytest.fixture(scope="module")
def kg(project_root: Path) -> KnowledgeGraph:
    return load_knowledge_graph(project_root / "data" / "kg")


@pytest.fixture(scope="module")
def project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def recipe(*lines: tuple[str, str, str]) -> Recipe:
    return Recipe(
        id="test-recipe",
        title="Test recipe",
        meal_types=frozenset({"dinner"}),
        servings=2,
        ingredients=tuple(
            IngredientLine(raw=f"{q} {u} {k}", name=k, quantity=Decimal(q), unit=u, kg_id=k)
            for q, u, k in lines
        ),
        source="Test",
        license="CC-BY-4.0",
    )


def nutrition(settings: Settings) -> NutritionSettings:
    return settings.nutrition


def chickpea_source() -> ScriptedNutrients:
    return ScriptedNutrients(
        {
            "Chickpea": hits(
                "Chickpea",
                (10, "Chickpeas, mature seeds, raw"),
                (11, "Chickpeas, mature seeds, canned, drained solids"),
            ),
            "Garlic": hits("Garlic", (20, "Garlic, raw")),
        },
        {
            10: food(10, "Chickpeas, mature seeds, raw", ("cup", "200")),
            11: food(11, "Chickpeas, mature seeds, canned, drained solids", ("can drained", "253")),
            20: food(20, "Garlic, raw", ("clove", "3")),
        },
    )


def test_units_are_collected_per_ingredient_without_grams() -> None:
    used = units_by_ingredient([recipe(("1", "can", "chickpea"), ("200", "g", "chickpea"))])
    assert used == {"chickpea": frozenset({"can"})}


def test_each_ingredient_is_linked_and_weighed(kg: KnowledgeGraph, settings: Settings) -> None:
    seen: list[tuple[str, str]] = []
    rows = build_nutrition_table(
        kg,
        [recipe(("1", "can", "chickpea"), ("2", "clove", "garlic"))],
        chickpea_source(),
        nutrition(settings),
        Overrides(),
        progress=lambda kg_id, outcome: seen.append((kg_id, outcome)),
    ).rows
    by_id = {row.kg_id: row for row in rows}
    assert by_id["chickpea"].fdc_id == 11
    assert by_id["chickpea"].linked_by == "linker"
    assert by_id["chickpea"].unit_weights["can"].grams == Decimal("253.000")
    assert by_id["garlic"].unit_weights["clove"].source == "FDC 20: 1 clove = 3 g"
    assert [kg_id for kg_id, _ in seen] == ["chickpea", "garlic"]


def test_a_food_without_complete_nutrients_falls_to_the_next_candidate(
    kg: KnowledgeGraph, settings: Settings
) -> None:
    source = chickpea_source()
    source.foods[11] = source.foods[11].model_copy(update={"per_100g": None})
    source.foods[10] = food(10, "Chickpeas, mature seeds, raw", ("can drained", "240"))
    rows = build_nutrition_table(
        kg, [recipe(("1", "can", "chickpea"))], source, nutrition(settings), Overrides()
    ).rows
    assert rows[0].fdc_id == 10


def test_a_later_candidate_is_used_when_the_first_cannot_weigh_a_unit(
    kg: KnowledgeGraph, settings: Settings
) -> None:
    source = ScriptedNutrients(
        {"Leek": hits("Leek", (50, "Leeks, raw"), (51, "Leeks, bulb and lower leaf, raw"))},
        {
            50: food(50, "Leeks, raw", ("cup", "89")),
            51: food(51, "Leeks, bulb and lower leaf, raw", ("leek", "89")),
        },
    )
    [row] = build_nutrition_table(
        kg, [recipe(("1", "piece", "leek"))], source, nutrition(settings), Overrides()
    ).rows
    assert row.fdc_id == 51
    assert row.unit_weights["piece"].grams == Decimal("89.000")


def test_a_piece_may_be_named_by_the_food_itself(kg: KnowledgeGraph, settings: Settings) -> None:
    source = ScriptedNutrients(
        {"Leek": hits("Leek", (50, "Leeks, raw"))},
        {50: food(50, "Leeks, raw", ("cup", "89"), ("leek", "89"))},
    )
    [row] = build_nutrition_table(
        kg, [recipe(("1", "piece", "leek"))], source, nutrition(settings), Overrides()
    ).rows
    assert row.unit_weights["piece"].source == "FDC 50: 1 leek = 89 g"


def test_gaps_fail_closed_and_name_each_ingredient(kg: KnowledgeGraph, settings: Settings) -> None:
    source = chickpea_source()
    source.foods[11] = food(11, "Chickpeas, canned", ("cup", "152"))
    with pytest.raises(ConfigError) as caught:
        build_nutrition_table(
            kg,
            [recipe(("1", "can", "chickpea"), ("1", "pinch", "salt"))],
            source,
            nutrition(settings),
            Overrides(),
        )
    assert "portion override" in caught.value.errors["chickpea"][0]
    assert "link override" in caught.value.errors["salt"][0]


def test_overrides_choose_the_food_and_the_portion(kg: KnowledgeGraph, settings: Settings) -> None:
    source = chickpea_source()
    source.foods[30] = food(30, "Salt, table", ("tsp", "6"))
    source.foods[40] = food(40, "Egg, whole, raw", ("medium", "44"), ("large", "50"))
    overrides = Overrides(
        links=(
            LinkOverride(kg_id="salt", fdc_id=30, reason="The linker found no table salt."),
            LinkOverride(kg_id="egg", fdc_id=40, reason="The linker found no raw whole egg."),
        ),
        portions=(
            PortionOverride(
                kg_id="egg", unit="piece", portion="large", reason="Recipes assume large eggs."
            ),
            PortionOverride(
                kg_id="chickpea",
                unit="can",
                grams=Decimal(240),
                source="A 15-oz can, drained",
                reason="Checking that a cited weight wins.",
            ),
        ),
    )
    rows = build_nutrition_table(
        kg,
        [recipe(("1", "pinch", "salt"), ("2", "piece", "egg"), ("1", "can", "chickpea"))],
        source,
        nutrition(settings),
        overrides,
    ).rows
    by_id = {row.kg_id: row for row in rows}
    assert by_id["salt"].linked_by == "override"
    assert by_id["salt"].link_score is None
    assert by_id["salt"].unit_weights["pinch"].grams == Decimal("0.375")
    assert by_id["egg"].unit_weights["piece"].grams == Decimal("50.000")
    assert by_id["chickpea"].unit_weights["can"].source == "A 15-oz can, drained"


def test_an_override_for_an_unused_ingredient_or_missing_portion_is_an_error(
    kg: KnowledgeGraph, settings: Settings
) -> None:
    overrides = Overrides(
        links=(LinkOverride(kg_id="tofu", fdc_id=1, reason="No recipe uses it here."),),
        portions=(
            PortionOverride(kg_id="garlic", unit="clove", portion="bulb", reason="Wrong name."),
        ),
    )
    with pytest.raises(ConfigError) as caught:
        build_nutrition_table(
            kg,
            [recipe(("2", "clove", "garlic"))],
            chickpea_source(),
            nutrition(settings),
            overrides,
        )
    assert set(caught.value.errors) == {"tofu", "garlic"}


def test_a_portion_override_needs_exactly_one_way_to_weigh() -> None:
    with pytest.raises(ValueError, match="either portion"):
        PortionOverride(kg_id="egg", unit="piece", reason="Neither way is given.")
    with pytest.raises(ValueError, match="either portion"):
        PortionOverride(
            kg_id="egg",
            unit="piece",
            portion="large",
            grams=Decimal(50),
            source="x",
            reason="Both ways are given.",
        )


def test_the_table_round_trips_through_its_file(
    kg: KnowledgeGraph, settings: Settings, tmp_path: Path
) -> None:
    rows = build_nutrition_table(
        kg, [recipe(("1", "can", "chickpea"))], chickpea_source(), nutrition(settings), Overrides()
    ).rows
    path = tmp_path / "ingredients.jsonl"
    path.write_text(render_nutrition_table(rows), encoding="utf-8")
    assert load_nutrition_table(path) == {row.kg_id: row for row in rows}


def test_overrides_load_from_yaml_and_default_to_none(tmp_path: Path) -> None:
    assert load_overrides(tmp_path / "missing.yaml") == Overrides()
    path = tmp_path / "overrides.yaml"
    path.write_text(
        "links:\n  - kg_id: egg\n    fdc_id: 0\n    reason: too short\n", encoding="utf-8"
    )
    with pytest.raises(ConfigError):
        load_overrides(path)


def test_archive_needs_are_optional_and_their_gaps_are_listed(
    kg: KnowledgeGraph, settings: Settings
) -> None:
    built = build_nutrition_table(
        kg,
        [recipe(("1", "cup", "chickpea"))],
        chickpea_source(),
        nutrition(settings),
        Overrides(),
        optional={"chickpea": {"cup", "piece", "g"}, "garlic": {"clove"}, "molasses": {"cup"}},
    )
    assert [row.kg_id for row in built.rows] == ["chickpea", "garlic"]
    chickpea = next(row for row in built.rows if row.kg_id == "chickpea")
    assert set(chickpea.unit_weights) == {"cup"}
    assert set(built.gaps) == {"chickpea", "molasses"}
    assert "piece" in built.gaps["chickpea"][0]


def test_an_unweighable_recipe_unit_still_fails_the_build(
    kg: KnowledgeGraph, settings: Settings
) -> None:
    with pytest.raises(ConfigError) as caught:
        build_nutrition_table(
            kg,
            [recipe(("1", "piece", "chickpea"))],
            chickpea_source(),
            nutrition(settings),
            Overrides(),
            optional={"chickpea": {"cup"}},
        )
    assert "chickpea" in caught.value.errors
