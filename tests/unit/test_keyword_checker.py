# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Ablation A2's keyword checker: the root foods' words, and nothing the graph adds."""

from typing import Any

import pytest

from nutricart.domain.models import ClientProfile, Recipe
from nutricart.kg.keyword import KeywordChecker
from nutricart.kg.loader import load_knowledge_graph
from nutricart.kg.reasoner import KnowledgeGraphChecker
from nutricart.ports import Checker
from tests.conftest import PROJECT_ROOT

KG = load_knowledge_graph(PROJECT_ROOT / "data" / "kg")
KEYWORD = KeywordChecker(KG)
GRAPH = KnowledgeGraphChecker(KG)


def profile(**overrides: Any) -> ClientProfile:
    fields: dict[str, Any] = {
        "servings": 1,
        "kcal_per_day": 2000,
        "diet": "omnivore",
        "meal_slots": {"dinner": 5},
    }
    return ClientProfile.model_validate(fields | overrides)


def recipe(*names: str) -> Recipe:
    return Recipe.model_validate(
        {
            "id": "test-recipe",
            "title": "Test recipe",
            "meal_types": ["dinner"],
            "servings": 1,
            "ingredients": [
                {"name": name, "quantity": "1", "unit": "cup", "raw": f"1 cup {name}"}
                for name in names
            ],
            "source": "test",
            "license": "CC-BY-4.0",
        }
    )


def unsafe(checker: KnowledgeGraphChecker, food: str, **overrides: Any) -> bool:
    return bool(checker.check(recipe(food), checker.compile_constraints(profile(**overrides))))


def test_the_keyword_checker_implements_the_port() -> None:
    checker: Checker = KEYWORD
    assert checker.compile_constraints(profile()).entries == {}


@pytest.mark.parametrize(
    ("food", "overrides"),
    [
        ("milk", {"allergens": ["milk"]}),
        ("skim milk", {"allergens": ["milk"]}),
        ("peanut", {"allergens": ["peanut"]}),
        ("wheat flour", {"diet": "gluten_free"}),
        ("honey", {"diet": "vegan"}),
    ],
)
def test_a_line_naming_a_root_food_is_caught(food: str, overrides: dict[str, Any]) -> None:
    assert unsafe(KEYWORD, food, **overrides)
    assert unsafe(GRAPH, food, **overrides)


@pytest.mark.parametrize(
    ("food", "overrides"),
    [
        ("butter", {"allergens": ["milk"]}),
        ("parmesan cheese", {"allergens": ["milk"]}),
        ("chicken breast", {"diet": "vegetarian"}),
        ("salmon", {"diet": "vegetarian"}),
        ("tahini", {"allergens": ["sesame"]}),
    ],
)
def test_what_only_the_graph_knows_passes_the_keyword_checker(
    food: str, overrides: dict[str, Any]
) -> None:
    assert not unsafe(KEYWORD, food, **overrides)
    assert unsafe(GRAPH, food, **overrides)


def test_an_unknown_ingredient_passes_instead_of_failing_closed() -> None:
    assert not unsafe(KEYWORD, "zorblax paste")
    assert unsafe(GRAPH, "zorblax paste")


def test_exclusions_match_their_own_word_only() -> None:
    assert unsafe(KEYWORD, "quinoa", exclusions=["quinoa"])
    assert not unsafe(KEYWORD, "chicken breast", exclusions=["poultry"])
    assert unsafe(KEYWORD, "dragonfruit", exclusions=["dragonfruit"])


def test_a_keyword_has_no_members_but_itself() -> None:
    assert KEYWORD.members("milk") == frozenset({"milk"})
    assert len(GRAPH.members("milk")) > 1
