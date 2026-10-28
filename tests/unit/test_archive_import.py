# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The archive import reads old measures, fails closed on names, and keeps only what rules allow."""

import json
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import pytest

from nutricart.domain.errors import ConfigError
from nutricart.kg.loader import load_knowledge_graph
from nutricart.nutrition.table import NUTRITION_FILE, load_nutrition_table
from nutricart.nutrition.verifier import recipe_per_serving
from nutricart.recipes.archive import (
    MANIFEST_FILE,
    RECIPES_FILE,
    REPORT_FILE,
    RULES_FILE,
    LineParser,
    LineProblem,
    ParsedLine,
    estimate_servings,
    import_records,
    load_rules,
    main_foods,
    meal_rule,
    parse_quantity,
    recipe_id,
    stated_servings,
    unlisted_main_foods,
    verify,
)
from nutricart.recipes.library import load_recipes
from tests.conftest import PROJECT_ROOT

DATA = PROJECT_ROOT / "data"
RULES = load_rules(DATA / RULES_FILE)
KG = load_knowledge_graph(DATA / "kg")
TABLE = load_nutrition_table(DATA / NUTRITION_FILE)
PARSER = LineParser(RULES, KG)


@pytest.mark.parametrize(
    ("text", "value", "rest"),
    [
        ("1 1/2 lbs. flour", Fraction(3, 2), "lbs. flour"),
        ("3/4 cup milk", Fraction(3, 4), "cup milk"),
        ("½ teaspoon salt", Fraction(1, 2), "teaspoon salt"),
        ("2 to 3 eggs", Fraction(2), "eggs"),
        ("seven eggs", Fraction(7), "eggs"),
        ("a quart of milk", Fraction(1), "quart of milk"),
        ("half a pint of cream", Fraction(1, 2), "pint of cream"),
        ("a quarter of a pound of sugar", Fraction(1, 4), "pound of sugar"),
        ("two and a half cups", Fraction(5, 2), "cups"),
        ("butter", None, "butter"),
    ],
)
def test_quantities_are_read_in_digits_and_words(
    text: str, value: Fraction | None, rest: str
) -> None:
    assert parse_quantity(text) == (value, rest)


def line(text: str) -> ParsedLine:
    parsed = PARSER.parse(text)
    assert isinstance(parsed, tuple)
    assert len(parsed) == 1
    return parsed[0]


@pytest.mark.parametrize(
    ("text", "quantity", "unit", "kg_id"),
    [
        ("- three table-spoonfuls of flour", "3", "tbsp", "wheat_flour"),
        ("- a quart of milk", "946", "ml", "milk"),
        ("- a quarter of a pound of white sugar", "113.4", "g", "sugar"),
        ("- seven eggs", "7", "piece", "egg"),
        ("- 2 cloves of garlic", "2", "clove", "garlic"),
        ("- one teaspoonful of soda", "1", "tsp", "baking_soda"),
        ("- a heaping cup of sweet milk", "1", "cup", "milk"),
        ("- half a dozen eggs", "6", "piece", "egg"),
    ],
)
def test_old_measures_become_library_units(text: str, quantity: str, unit: str, kg_id: str) -> None:
    parsed = line(text)
    assert (parsed.quantity, parsed.unit, parsed.kg_id) == (Decimal(quantity), unit, kg_id)


def test_water_is_left_out_and_salt_and_pepper_become_pinches() -> None:
    assert PARSER.parse("- water") == ()
    both = PARSER.parse("- Salt and Pepper to Taste")
    assert isinstance(both, tuple)
    assert [(item.kg_id, item.unit) for item in both] == [
        ("salt", "pinch"),
        ("black_pepper", "pinch"),
    ]


def test_a_line_without_a_quantity_or_with_an_unknown_name_is_a_problem() -> None:
    assert PARSER.parse("- butter") == LineProblem("quantity", "butter", "butter")
    unknown = PARSER.parse("- twelve drachms of ambergris")
    assert isinstance(unknown, LineProblem)
    assert unknown.reason == "unknown"


def test_cloves_alone_are_the_spice_and_cloves_of_garlic_are_garlic() -> None:
    assert line("- twelve cloves").kg_id == "clove"
    assert line("- 2 cloves of garlic").kg_id == "garlic"


@pytest.mark.parametrize("text", ["- 2 ounces of anchovy cream", "- 2 slices of buttered toast"])
def test_a_name_never_drops_a_word_that_names_an_ingredient(text: str) -> None:
    # Reading "anchovy cream" as cream would hide the fish; "buttered toast" as bread, the milk.
    problem = PARSER.parse(text)
    assert isinstance(problem, LineProblem)
    assert problem.reason == "unknown"
    assert line("- nine large pippin apples").kg_id == "apple"


def test_a_prepared_food_in_the_graph_keeps_what_it_is_made_from() -> None:
    assert line("- 2 ounces of anchovy butter").kg_id == "anchovy_butter"


def test_historical_names_resolve_only_for_the_import() -> None:
    assert KG.resolve("soda") is None
    assert KG.resolve("soda", historical=True) == "baking_soda"


@pytest.mark.parametrize(
    ("title", "meal_type"),
    [
        ("Tomato Sauce", None),
        ("Chicken Salad", "lunch"),
        ("Fish Cakes", "dinner"),
        ("Ginger Cakes", "snack"),
        ("Buckwheat Griddle-Cakes", "breakfast"),
    ],
)
def test_the_first_title_rule_assigns_the_meal_type(title: str, meal_type: str | None) -> None:
    matched = meal_rule(title, RULES)
    assert matched is not None
    assert matched[1] == meal_type


def test_a_title_no_rule_matches_has_no_meal_type() -> None:
    assert meal_rule("Boiled Potatoes", RULES) is None


@pytest.mark.parametrize(
    "title",
    ["Batter for Meat Pie", "Suet Pudding, to Serve with Roast Meat", "Dumplings For Stew"],
)
def test_what_an_accompaniment_goes_with_never_assigns_a_meal_type(title: str) -> None:
    assert meal_rule(title, RULES) is None


FOODS = main_foods(RULES, KG)


@pytest.mark.parametrize(
    ("title", "listed", "missing"),
    [
        ("Chicken Country Captain", ["ghee", "onion"], ("chicken",)),
        ("Stewed Steak with Vegetables", ["carrot", "gravy"], ("beef",)),
        ("Mutton Stew", ["mutton", "onion"], ()),
        # A kind of the named food is enough: bacon and pork are meat.
        ("Sausage-Meat Cakes", ["pork", "bacon"], ()),
        # Foods joined by "or" are alternatives; one of them is enough.
        ("Veal or Mutton Broth", ["mutton", "barley"], ()),
        ("Veal or Mutton Broth", ["barley"], ("mutton", "veal")),
        ("Pie without Meat", ["apple"], ()),
        # Only the dish itself is read, not what it is served with.
        ("Parsley and Butter, to Serve with Boiled Fowls", ["parsley", "butter"], ()),
    ],
)
def test_a_main_food_the_title_names_must_be_listed(
    title: str, listed: list[str], missing: tuple[str, ...]
) -> None:
    assert unlisted_main_foods(title, listed, FOODS, RULES, KG) == missing


def test_a_main_food_word_that_names_no_ingredient_is_a_config_error() -> None:
    rules = RULES.model_copy(update={"main_foods": ("moonbeam",)})
    with pytest.raises(ConfigError):
        main_foods(rules, KG)


@pytest.mark.parametrize(
    ("text", "servings"),
    [("Enough for six persons.", 6), ("Makes 4 servings.", 4), ("Bake an hour.", None)],
)
def test_a_stated_yield_is_read(text: str, servings: int | None) -> None:
    assert stated_servings(text) == servings


def test_an_estimated_yield_is_energy_over_the_reference_clamped() -> None:
    flour = line("- 2 cups flour")
    estimate = estimate_servings([flour], "snack", TABLE, RULES)
    assert estimate is not None
    assert RULES.servings.min <= estimate <= RULES.servings.max
    huge = line("- 20 pounds of flour")
    assert estimate_servings([huge], "snack", TABLE, RULES) == RULES.servings.max


def record(title: str, *lines: str, body_extra: str = "") -> dict[str, object]:
    body = "## Ingredients\n\n" + "\n".join(lines) + "\n\n## Directions\n\n1. Bake." + body_extra
    return {
        "title": title,
        "slug": title.lower().replace(" ", "-"),
        "collection": "ye-old-american",
        "author": "Test Author",
        "body": body,
        "source_title": "A Test Book",
        "source_url": "https://www.gutenberg.org/ebooks/1",
        "source_year": "1896",
    }


def test_each_rule_drops_what_it_must_and_the_report_counts_it() -> None:
    records = [
        record("Ginger Cakes", "- 2 cups flour", "- 1 cup milk", body_extra=" Serves six persons."),
        record("Plain Cakes", "- butter"),
        record("Odd Cakes", "- 2 cups of moonbeams"),
        record("Boiled Potatoes", "- 6 potatoes"),
        record("No List", body_extra=""),
        record("Chicken Curry", "- 2 onions", "- 1 teaspoon turmeric"),
    ]
    recipes, report = import_records(records, RULES, KG, TABLE)
    assert [recipe.title for recipe in recipes] == ["Ginger Cakes"]
    [kept] = recipes
    assert kept.servings == 6
    assert kept.license == "Unlicense"
    assert kept.provenance is not None
    assert not kept.provenance.servings_estimated
    assert kept.provenance.meal_rule == "snack:cake"
    assert str(kept.steps_url).endswith("/collections/ye-old-american/recipes/ginger-cakes.md")
    assert report.read == 6
    assert report.dropped == {
        "a main food the title names is not listed": 1,
        "a line without a quantity": 1,
        "an unknown ingredient": 1,
        "no meal type": 1,
        "no ingredient list": 1,
    }
    assert report.unknown == {"moonbeams": 1}


def test_ids_are_readable_unique_and_never_use_the_variant_separator() -> None:
    first = recipe_id("ye-old-american", "baked-apples-2")
    assert first.startswith("ar-baked-apples-2-")
    assert first != recipe_id("jewish-kitchen", "baked-apples-2")
    assert "_" not in first


def test_a_source_file_that_differs_from_the_manifest_is_refused(tmp_path: Path) -> None:
    source = tmp_path / "recipes.jsonl"
    source.write_text("{}\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        verify({"collections/x/recipes.jsonl": source}, {"files": {}})


def test_the_committed_library_matches_its_report_and_the_graph() -> None:
    recipes = load_recipes(DATA / RECIPES_FILE)
    report = json.loads((DATA / REPORT_FILE).read_text(encoding="utf-8"))
    manifest = json.loads((DATA / MANIFEST_FILE).read_text(encoding="utf-8"))
    assert report["kept"] == len(recipes) > 0
    assert report["read"] == report["kept"] + sum(report["dropped"].values())
    assert manifest["commit"] == RULES.source.commit
    assert len(manifest["files"]) == len(RULES.collections)
    assert len({recipe.id for recipe in recipes}) == len(recipes)
    for recipe in recipes:
        assert recipe.license == "Unlicense"
        assert recipe.provenance is not None
        assert recipe.provenance.collection in RULES.collections
        assert all(item.kg_id in KG.ingredient_ids for item in recipe.ingredients)
        # Rule 4: every kept recipe can be weighed the way planning weighs it.
        assert recipe_per_serving(recipe, TABLE).kcal > 0


COUNTING = LineParser(
    RULES, KG, frozenset(kg_id for kg_id, row in TABLE.items() if "piece" in row.unit_weights)
)


def amount_from(line_text: str, method: str) -> ParsedLine | None:
    problem = COUNTING.parse(line_text)
    assert isinstance(problem, LineProblem)
    return COUNTING.from_method(problem, line_text, method)


@pytest.mark.parametrize(
    ("line_text", "method", "quantity", "unit"),
    [
        ("- flour", "Mix three table-spoonfuls of flour with a quart of milk.", "3", "tbsp"),
        ("- cloves", "Add a bay leaf, half a dozen cloves and some mace.", "6", "piece"),
        ("- flour", "Add three and one half cups flour, and beat well.", "3.5", "cup"),
        ("- onion", "Slice an onion into the pan.", "1", "piece"),
    ],
)
def test_a_missing_amount_is_read_from_the_method(
    line_text: str, method: str, quantity: str, unit: str
) -> None:
    found = amount_from(line_text, method)
    assert found is not None
    assert (found.quantity, found.unit) == (Decimal(quantity), unit)
    assert "amount from the method" in found.raw


@pytest.mark.parametrize(
    ("line_text", "method"),
    [
        # A part of the food is not the food.
        ("- eggs", "Stir in the yolks of two eggs."),
        ("- lemon", "Add the juice of half a lemon."),
        # A ratio is not an amount, before or after the food.
        ("- sugar", "To each quart of juice allow a pound of sugar."),
        ("- sugar", "Make a syrup of 3/4 pound sugar to 1 pound citron."),
        # Vague amounts, and a measure left out.
        ("- sugar", "Sprinkle a little sugar over the top."),
        ("- wine", "Add 4 tablespoonfuls of water, 2 of wine."),
        # A dish of the food counted bare, and a food the table cannot weigh by the piece.
        ("- beef stock", "Add a good beef stock and bake."),
        # A line that names a use may share its food with another use.
        ("- butter for greasing", "Cream a quarter of a pound of butter with the sugar."),
        # The method names the food without an amount.
        ("- butter", "Fry in butter until brown."),
    ],
)
def test_no_amount_is_taken_where_the_method_does_not_state_one(
    line_text: str, method: str
) -> None:
    assert amount_from(line_text, method) is None


def test_a_recipe_whose_amounts_the_method_states_is_kept_and_says_so() -> None:
    method = " Serves six persons. Mix two cups of flour with one cup of milk."
    kept = record("Ginger Cakes", "- flour", "- milk", body_extra=method)
    [recipe], report = import_records([kept], RULES, KG, TABLE)
    assert recipe.provenance is not None
    assert recipe.provenance.amounts_from_method == 2
    assert report.from_method == 2


def test_a_stated_yield_is_not_enough_when_a_line_cannot_be_weighed() -> None:
    unweighable = {kg_id: row for kg_id, row in TABLE.items() if kg_id != "wheat_flour"}
    records = [
        record("Ginger Cakes", "- 2 cups flour", "- 1 cup milk", body_extra=" Serves six persons.")
    ]
    recipes, report = import_records(records, RULES, KG, unweighable)
    assert recipes == ()
    assert report.dropped == {"an ingredient the nutrient table cannot weigh": 1}
    # The needs still name every ingredient and unit, so the table can learn to weigh them.
    assert report.needs == {"wheat_flour": {"cup"}, "milk": {"cup"}}
    assert json.loads(report.render_needs()) == {"milk": ["cup"], "wheat_flour": ["cup"]}


def test_a_kept_line_is_in_a_unit_planning_can_weigh() -> None:
    # Without a cup weight for flour, a cup is weighed through another volume unit and the
    # kept line is written in grams, with the line as written kept in raw.
    flour = TABLE["wheat_flour"]
    weights = {unit: weight for unit, weight in flour.unit_weights.items() if unit != "cup"}
    assert any(unit in weights for unit in ("tbsp", "tsp", "ml"))
    no_cup = {**TABLE, "wheat_flour": flour.model_copy(update={"unit_weights": weights})}
    records = [
        record("Ginger Cakes", "- 2 cups flour", "- 1 cup milk", body_extra=" Serves six persons.")
    ]
    [kept], _ = import_records(records, RULES, KG, no_cup)
    line = next(item for item in kept.ingredients if item.kg_id == "wheat_flour")
    assert (line.unit, line.raw) == ("g", "2 cups flour")
    assert recipe_per_serving(kept, no_cup).kcal > 0
