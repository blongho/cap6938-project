# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Closure and checking over the real knowledge graph."""

from __future__ import annotations

from typing import Any

import networkx as nx
import pytest
from hypothesis import given
from hypothesis import strategies as st

from nutricart.domain.models import ClientProfile, Recipe
from nutricart.domain.vocabulary import ALLERGEN_CLASSES, DIETS
from nutricart.kg.loader import NodeKind, Relation, load_knowledge_graph, node_key
from nutricart.kg.reasoner import UNKNOWN_INGREDIENT_STEP, KnowledgeGraphChecker
from nutricart.ports import Checker
from tests.conftest import PROJECT_ROOT

KG = load_knowledge_graph(PROJECT_ROOT / "data" / "kg")
CHECKER = KnowledgeGraphChecker(KG)
INGREDIENT_IDS = sorted(KG.ingredient_ids)
# The oracle walks every edge except diet inclusion, which runs between diets and would make
# an ingredient that breaks one diet appear to break every diet that diet includes.
REACHABLE: nx.DiGraph[str] = nx.DiGraph(
    (source, target)
    for source, target, relation in KG.graph.edges(keys=True)
    if relation != Relation.INCLUDES.value
)


def profile(**overrides: Any) -> ClientProfile:
    fields: dict[str, Any] = {
        "servings": 2,
        "kcal_per_day": 2000,
        "diet": "omnivore",
        "meal_slots": {"dinner": 5},
    }
    return ClientProfile.model_validate(fields | overrides)


def recipe(*lines: dict[str, str]) -> Recipe:
    ingredients = [{"quantity": "1", "unit": "cup", "raw": line["name"]} | line for line in lines]
    return Recipe.model_validate(
        {
            "id": "test-recipe",
            "title": "Test recipe",
            "meal_types": ["dinner"],
            "servings": 2,
            "ingredients": ingredients,
            "source": "test",
            "license": "CC-BY-4.0",
        }
    )


def path_for(kg_id: str, **overrides: Any) -> tuple[str, ...] | None:
    entry = CHECKER.compile_constraints(profile(**overrides)).entries.get(kg_id)
    return None if entry is None else entry.kg_path


def test_checker_implements_the_port() -> None:
    checker: Checker = CHECKER
    assert checker.compile_constraints(profile()).entries == {}


@pytest.mark.parametrize(
    ("allergen", "kg_id", "expected"),
    [
        ("milk", "whey", ("Whey", "Milk", "Allergen: Milk")),
        ("milk", "ghee", ("Ghee", "Butter", "Milk", "Allergen: Milk")),
        ("milk", "lactose_free_milk", ("Lactose-free milk", "Milk", "Allergen: Milk")),
        (
            "milk",
            "caesar_dressing",
            ("Caesar dressing", "Parmigiano-Reggiano", "Cheese", "Milk", "Allergen: Milk"),
        ),
        ("sesame", "hummus", ("Hummus", "Tahini", "Sesame seed", "Allergen: Sesame")),
        ("fish", "fish_sauce", ("Fish sauce", "Anchovy", "Fish", "Allergen: Fish")),
        (
            "fish",
            "worcestershire_sauce",
            ("Worcestershire sauce", "Anchovy", "Fish", "Allergen: Fish"),
        ),
        ("soy", "soy_sauce", ("Soy sauce", "Soybean", "Allergen: Soybean")),
        ("wheat", "soy_sauce", ("Soy sauce", "Wheat", "Allergen: Wheat")),
        ("tree_nut", "pesto", ("Pesto", "Pine nut", "Tree nut", "Allergen: Tree nuts")),
        ("peanut", "peanut_oil", ("Peanut oil", "Peanut", "Allergen: Peanut")),
        ("egg", "mayonnaise", ("Mayonnaise", "Egg", "Allergen: Egg")),
        (
            "shellfish",
            "shrimp",
            ("Shrimp", "Crustacean shellfish", "Allergen: Crustacean shellfish"),
        ),
    ],
)
def test_hidden_allergens_are_closed_over_the_graph(
    allergen: str, kg_id: str, expected: tuple[str, ...]
) -> None:
    assert path_for(kg_id, allergens=[allergen]) == expected


@pytest.mark.parametrize(
    ("allergen", "kg_id"),
    [
        ("milk", "almond_milk"),
        ("milk", "coconut_milk"),
        ("tree_nut", "coconut"),
        ("shellfish", "oyster"),
        ("shellfish", "oyster_sauce"),
        ("wheat", "buckwheat"),
    ],
)
def test_look_alikes_are_not_forbidden(allergen: str, kg_id: str) -> None:
    assert path_for(kg_id, allergens=[allergen]) is None


@pytest.mark.parametrize(
    ("diet", "kg_id", "expected"),
    [
        ("vegetarian", "gelatin", ("Gelatin", "Diet: Vegetarian")),
        ("vegetarian", "oyster", ("Oyster", "Mollusc", "Diet: Vegetarian")),
        (
            "vegetarian",
            "chicken_broth",
            ("Chicken broth", "Chicken", "Poultry", "Diet: Pescatarian", "Diet: Vegetarian"),
        ),
        ("vegan", "honey", ("Honey", "Diet: Vegan")),
        ("vegan", "whey", ("Whey", "Milk", "Diet: Vegan")),
        (
            "vegan",
            "fish_sauce",
            ("Fish sauce", "Anchovy", "Fish", "Diet: Vegetarian", "Diet: Vegan"),
        ),
        ("vegan", "bacon", ("Bacon", "Pork", "Meat", "Diet: Pescatarian", "Diet: Vegan")),
        ("pescatarian", "chicken", ("Chicken", "Poultry", "Diet: Pescatarian")),
        ("gluten_free", "couscous", ("Couscous", "Wheat", "Diet: Gluten-free")),
        ("gluten_free", "malt", ("Malt", "Barley", "Diet: Gluten-free")),
        ("gluten_free", "rye_bread", ("Rye bread", "Rye", "Diet: Gluten-free")),
        ("gluten_free", "oats", ("Oats", "Diet: Gluten-free")),
    ],
)
def test_diet_rules_include_stricter_diets(
    diet: str, kg_id: str, expected: tuple[str, ...]
) -> None:
    assert path_for(kg_id, diet=diet) == expected


@pytest.mark.parametrize(
    ("diet", "kg_id"),
    [
        ("vegetarian", "whey"),
        ("vegetarian", "honey"),
        ("pescatarian", "salmon"),
        ("gluten_free", "gluten_free_oats"),
        ("gluten_free", "buckwheat"),
    ],
)
def test_diets_allow_what_they_allow(diet: str, kg_id: str) -> None:
    assert path_for(kg_id, diet=diet) is None


@pytest.mark.parametrize("diet", ["omnivore", "low_carb"])
def test_unrestricted_profiles_forbid_nothing(diet: str) -> None:
    assert CHECKER.compile_constraints(profile(diet=diet)).entries == {}


def test_diets_in_force_follow_inclusion() -> None:
    assert CHECKER.diets_in_force("vegan") == ("vegan", "vegetarian", "pescatarian")
    assert CHECKER.diets_in_force("gluten_free") == ("gluten_free",)


def test_the_most_safety_critical_reason_wins() -> None:
    entry = CHECKER.compile_constraints(profile(diet="vegan", allergens=["milk"])).entries["whey"]
    assert entry.rule == "allergen"


class TestExclusions:
    def test_exclusions_close_over_the_family(self) -> None:
        compiled = CHECKER.compile_constraints(profile(exclusions=["cheese", "pork"]))
        assert compiled.entries["cheddar"].kg_path == ("Cheddar", "Cheese", "Exclusion: cheese")
        assert compiled.entries["lard"].kg_path == ("Lard", "Pork", "Exclusion: pork")
        assert "milk" not in compiled.entries

    def test_exclusions_resolve_through_aliases(self) -> None:
        compiled = CHECKER.compile_constraints(profile(exclusions=["coriander leaves"]))
        assert compiled.entries["cilantro"].rule == "exclusion"
        assert compiled.unresolved_exclusions == frozenset()

    def test_unknown_exclusions_are_enforced_by_word(self) -> None:
        compiled = CHECKER.compile_constraints(profile(exclusions=["durian"]))
        assert compiled.unresolved_exclusions == frozenset({"durian"})
        violations = CHECKER.check(
            recipe({"name": "rice"}, {"name": "fried durians", "raw": "2 cups fried durians"}),
            compiled,
        )
        assert [(v.ingredient, v.rule) for v in violations if v.rule == "exclusion"] == [
            ("fried durians", "exclusion")
        ]

    def test_singular_exclusions_resolve_to_plural_nodes(self) -> None:
        compiled = CHECKER.compile_constraints(profile(exclusions=["pea"]))
        assert compiled.entries["peas"].kg_path == ("Peas", "Exclusion: pea")

    def test_word_matching_needs_whole_words(self) -> None:
        compiled = CHECKER.compile_constraints(profile(exclusions=["nut"]))
        assert compiled.unresolved_exclusions == frozenset({"nut"})
        violations = CHECKER.check(
            recipe({"name": "peanut butter"}, {"name": "mixed nuts"}), compiled
        )
        assert {(v.ingredient, v.rule) for v in violations} == {
            ("mixed nuts", "unknown_ingredient"),
            ("mixed nuts", "exclusion"),
        }


class TestCheckFailsClosed:
    def test_unknown_ingredients_are_violations_even_without_constraints(self) -> None:
        [violation] = CHECKER.check(
            recipe({"name": "dragonfruit powder"}), CHECKER.compile_constraints(profile())
        )
        assert violation.rule == "unknown_ingredient"
        assert violation.kg_path == ("dragonfruit powder", UNKNOWN_INGREDIENT_STEP)
        assert violation.recipe_id == "test-recipe"

    def test_an_unknown_kg_id_is_a_violation_even_if_the_name_resolves(self) -> None:
        violations = CHECKER.check(
            recipe({"name": "rice", "kg_id": "not_in_graph"}),
            CHECKER.compile_constraints(profile()),
        )
        assert [v.rule for v in violations] == ["unknown_ingredient"]

    def test_a_wrong_kg_id_cannot_hide_an_allergen(self) -> None:
        compiled = CHECKER.compile_constraints(profile(allergens=["sesame"]))
        violations = CHECKER.check(recipe({"name": "tahini", "kg_id": "chickpea"}), compiled)
        assert [v.kg_path for v in violations] == [("Tahini", "Sesame seed", "Allergen: Sesame")]

    def test_plurals_and_aliases_resolve(self) -> None:
        compiled = CHECKER.compile_constraints(profile(allergens=["fish", "egg"]))
        violations = CHECKER.check(recipe({"name": "anchovies"}, {"name": "large eggs"}), compiled)
        assert [v.rule for v in violations] == ["allergen", "allergen"]

    def test_repeated_lines_report_once(self) -> None:
        compiled = CHECKER.compile_constraints(profile(allergens=["milk"]))
        violations = CHECKER.check(recipe({"name": "butter"}, {"name": "butter"}), compiled)
        assert len(violations) == 1

    def test_compilation_is_deterministic(self) -> None:
        busy = profile(diet="vegan", allergens=["milk", "soy"], exclusions=["durian", "pork"])
        assert CHECKER.compile_constraints(busy) == CHECKER.compile_constraints(busy)


def _reaches(kg_id: str, kind: NodeKind, target: str) -> bool:
    source, goal = node_key(NodeKind.INGREDIENT, kg_id), node_key(kind, target)
    return source in REACHABLE and goal in REACHABLE and nx.has_path(REACHABLE, source, goal)


@given(
    allergens=st.sets(st.sampled_from(ALLERGEN_CLASSES)),
    diet=st.sampled_from(DIETS),
    kg_ids=st.lists(st.sampled_from(INGREDIENT_IDS), min_size=1, max_size=8),
)
def test_checker_agrees_with_graph_reachability(
    allergens: set[str], diet: str, kg_ids: list[str]
) -> None:
    """A recipe is flagged exactly when one of its ingredients reaches a cause in the graph."""
    diets = {diet, *nx.descendants(KG.diet_includes, diet)}
    lines = [{"name": KG.label(NodeKind.INGREDIENT, kg_id), "kg_id": kg_id} for kg_id in kg_ids]
    unsafe = {
        line["name"].lower()
        for line in lines
        if any(_reaches(line["kg_id"], NodeKind.ALLERGEN, a) for a in allergens)
        or any(_reaches(line["kg_id"], NodeKind.DIET, d) for d in diets)
    }

    compiled = CHECKER.compile_constraints(profile(diet=diet, allergens=sorted(allergens)))
    flagged = {v.ingredient for v in CHECKER.check(recipe(*lines), compiled)}
    assert flagged == unsafe
