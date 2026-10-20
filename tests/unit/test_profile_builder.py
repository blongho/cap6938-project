# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The note's words are mapped through the knowledge graph, and unclear words fail closed."""

from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from nutricart.config import IntakeSettings, Settings
from nutricart.domain.errors import ParseError
from nutricart.domain.models import ClientProfile, IntakeExtraction
from nutricart.kg.loader import load_knowledge_graph
from nutricart.parser.profile import ProfileBuilder
from nutricart.yamlio import read_mapping
from tests.conftest import PROJECT_ROOT

KG = load_knowledge_graph(PROJECT_ROOT / "data" / "kg")
BASE_INTAKE = IntakeSettings.model_validate(
    read_mapping(PROJECT_ROOT / "config" / "base.yaml", shown="base.yaml", message="")["intake"]
)
NO_MEALS = {"breakfast": None, "lunch": None, "dinner": None, "snack": None}
GLUTEN_ROOTS = {"wheat", "barley", "rye", "oats"}


def extraction(**changes: Any) -> IntakeExtraction:
    fields: dict[str, Any] = {
        "servings": 1,
        "kcal_per_day": 2000,
        "diets": [],
        "allergies": [],
        "avoid": [],
        "likes": [],
        "meals": NO_MEALS,
        "meals_per_day": None,
        "macros": None,
    }
    return IntakeExtraction.model_validate(fields | changes)


@pytest.fixture
def builder(settings: Settings) -> ProfileBuilder:
    return ProfileBuilder(KG, settings.intake)


def build(builder: ProfileBuilder, **changes: Any) -> ClientProfile:
    return builder.build(extraction(**changes))


@pytest.mark.parametrize(
    ("phrase", "allergen"),
    [
        ("dairy", "milk"),
        ("Milk", "milk"),
        ("eggs", "egg"),
        ("Tree Nuts", "tree_nut"),
        ("peanuts", "peanut"),
        ("soy", "soy"),
        ("shellfish", "shellfish"),
        ("sesame", "sesame"),
        ("fish", "fish"),
        ("wheat", "wheat"),
        ("Peanut allergy", "peanut"),
        ("allergic to sesame", "sesame"),
        ("egg intolerance", "egg"),
        ("shellfish allergies", "shellfish"),
        ("tree nut allergy (cashew, walnut)", "tree_nut"),
        ("milk (confirmed by skin-prick test)", "milk"),
    ],
)
def test_allergy_words_map_to_allergen_classes(
    builder: ProfileBuilder, phrase: str, allergen: str
) -> None:
    profile = build(builder, allergies=[phrase])
    assert profile.allergens == {allergen}
    assert profile.exclusions == frozenset()
    assert profile.ambiguities == ()


def test_an_ambiguous_allergy_excludes_every_meaning_and_asks(builder: ProfileBuilder) -> None:
    profile = build(builder, allergies=["nuts"])
    assert profile.allergens == {"tree_nut", "peanut"}
    [question] = profile.ambiguities
    assert "'nuts'" in question
    assert "tree nuts or peanut" in question


def test_an_ambiguous_dislike_excludes_every_kind_without_asking(builder: ProfileBuilder) -> None:
    profile = build(builder, avoid=["nuts"])
    assert profile.allergens == frozenset()
    assert profile.exclusions == {"tree nut", "peanut"}
    assert profile.ambiguities == ()


def test_an_allergy_to_one_food_excludes_that_food(builder: ProfileBuilder) -> None:
    profile = build(builder, allergies=["shrimp"])
    assert profile.allergens == frozenset()
    assert profile.exclusions == {"shrimp"}


@pytest.mark.parametrize("phrase", ["kiwi", "nightshades", "regular", "kiwi allergy"])
def test_an_unknown_allergy_is_excluded_by_name_and_questioned(
    builder: ProfileBuilder, phrase: str
) -> None:
    profile = build(builder, allergies=[phrase])
    assert profile.exclusions == {phrase.removesuffix(" allergy")}
    [question] = profile.ambiguities
    assert f"'{phrase}'" in question


def test_an_unknown_dislike_is_excluded_by_name_without_asking(builder: ProfileBuilder) -> None:
    profile = build(builder, avoid=["Durians", "beets"])
    assert profile.exclusions == {"durians", "beet"}
    assert profile.ambiguities == ()


@pytest.mark.parametrize(
    ("phrase", "diet"),
    [
        ("plant-based", "vegan"),
        ("Pescetarian", "pescatarian"),
        ("keto", "low_carb"),
        ("low carb", "low_carb"),
        ("lacto-ovo vegetarian", "vegetarian"),
        ("gluten-free", "gluten_free"),
        ("no restrictions", "omnivore"),
    ],
)
def test_diet_words_map_to_diets(builder: ProfileBuilder, phrase: str, diet: str) -> None:
    profile = build(builder, diets=[phrase])
    assert profile.diet == diet
    assert profile.ambiguities == ()


@pytest.mark.parametrize("phrase", ["celiac", "gluten", "gluten sensitivity"])
def test_a_gluten_allergy_means_the_gluten_free_diet(builder: ProfileBuilder, phrase: str) -> None:
    assert build(builder, allergies=[phrase]).diet == "gluten_free"


def test_no_diet_means_the_default(builder: ProfileBuilder) -> None:
    assert build(builder).diet == "omnivore"


def test_an_unknown_diet_is_questioned(builder: ProfileBuilder) -> None:
    profile = build(builder, diets=["Mediterranean"])
    assert profile.diet == "omnivore"
    [question] = profile.ambiguities
    assert "'Mediterranean'" in question
    assert "Gluten-free" in question


def test_a_free_from_diet_excludes_the_food(builder: ProfileBuilder) -> None:
    profile = build(builder, diets=["dairy-free"])
    assert profile.diet == "omnivore"
    assert profile.exclusions == {"milk"}


def test_an_included_diet_adds_nothing(builder: ProfileBuilder) -> None:
    profile = build(builder, diets=["vegetarian", "vegan"])
    assert profile.diet == "vegan"
    assert profile.exclusions == frozenset()


def test_the_default_diet_gives_way_to_a_named_one(builder: ProfileBuilder) -> None:
    assert build(builder, diets=["omnivore", "pescatarian"]).diet == "pescatarian"


@pytest.mark.parametrize("order", [["gluten-free", "vegetarian"], ["vegetarian", "gluten-free"]])
def test_a_second_diet_is_folded_into_exclusions_whatever_the_order(
    builder: ProfileBuilder, order: list[str]
) -> None:
    profile = build(builder, diets=order)
    assert profile.diet == "vegetarian"
    assert profile.exclusions == GLUTEN_ROOTS
    assert profile.ambiguities == ()


def test_a_macro_diet_stays_the_diet_and_others_become_exclusions(
    builder: ProfileBuilder,
) -> None:
    profile = build(builder, diets=["vegetarian", "keto"])
    assert profile.diet == "low_carb"
    assert {"meat", "poultry", "fish"} <= profile.exclusions


def test_meals_default_when_the_note_names_none(
    builder: ProfileBuilder, settings: Settings
) -> None:
    assert build(builder).meal_slots == settings.intake.default_meal_slots


def test_only_the_meals_the_note_names_are_planned(builder: ProfileBuilder) -> None:
    meals = NO_MEALS | {"dinner": 5, "lunch": 0}
    assert build(builder, meals=meals).meal_slots == {"dinner": 5}


def test_a_complete_macro_split_is_kept(builder: ProfileBuilder) -> None:
    profile = build(builder, macros={"protein_pct": 20, "fat_pct": 30, "carb_pct": 50})
    assert profile.macro_targets is not None
    assert profile.macro_targets.protein_pct == 20


def test_a_macro_split_that_misses_100_is_questioned(builder: ProfileBuilder) -> None:
    profile = build(builder, macros={"protein_pct": 30, "fat_pct": 30, "carb_pct": 45})
    assert profile.macro_targets is None
    [question] = profile.ambiguities
    assert "105%" in question


def test_servings_default_when_the_note_names_no_household(
    builder: ProfileBuilder, settings: Settings
) -> None:
    assert build(builder, servings=None).servings == settings.intake.default_servings


def test_a_missing_calorie_target_blocks_the_profile(builder: ProfileBuilder) -> None:
    with pytest.raises(ParseError) as caught:
        build(builder, kcal_per_day=None)
    assert list(caught.value.errors) == ["kcal_per_day"]


@pytest.mark.parametrize(
    ("changes", "field"),
    [({"kcal_per_day": 5000}, "kcal_per_day"), ({"servings": 12}, "servings")],
)
def test_values_outside_the_supported_range_block_the_profile(
    builder: ProfileBuilder, changes: dict[str, Any], field: str
) -> None:
    with pytest.raises(ParseError) as caught:
        build(builder, **changes)
    assert field in caught.value.errors
    assert "5000" not in str(caught.value.errors)


@given(st.text(alphabet="abcdefghijklmnopqrstuvwxyz -", min_size=1, max_size=24))
def test_no_allergy_word_is_ever_silently_dropped(phrase: str) -> None:
    if not phrase.strip(" -"):
        return
    profile = ProfileBuilder(KG, BASE_INTAKE).build(extraction(allergies=[phrase]))
    assert (
        profile.allergens
        or profile.exclusions
        or profile.diet != "omnivore"
        or (profile.ambiguities)
    )


@pytest.mark.parametrize(
    ("like", "tags"),
    [
        ("Mexican food", {"mexican"}),
        ("quick weeknight dinners", {"quick"}),
        ("soups and salads for lunch", {"soup", "salad"}),
        ("Asian stir-fries and noodle dishes", {"chinese", "japanese", "thai", "vietnamese"}),
        ("higher-protein lunches", {"high-protein"}),
        ("a Mediterranean style of eating", {"mediterranean", "greek", "spanish"}),
        ("hearty comfort food", {"comfort"}),
        ("Middle Eastern dishes", {"middle-eastern"}),
    ],
)
def test_likes_map_to_recipe_tags(builder: ProfileBuilder, like: str, tags: set[str]) -> None:
    profile = build(builder, likes=[like])
    assert profile.preferences == tags
    assert profile.ambiguities == ()


def test_a_like_without_a_tag_is_dropped_without_a_question(builder: ProfileBuilder) -> None:
    profile = build(builder, likes=["food her grandmother made", "anything colourful"])
    assert profile.preferences == frozenset()
    assert profile.ambiguities == ()


def test_a_preference_never_changes_what_is_forbidden(builder: ProfileBuilder) -> None:
    plain = build(builder, allergies=["peanuts"], avoid=["mushrooms"])
    liked = build(builder, allergies=["peanuts"], avoid=["mushrooms"], likes=["Thai curries"])
    assert liked.preferences == {"thai", "curry"}
    assert liked.model_copy(update={"preferences": frozenset()}) == plain


@pytest.mark.parametrize(
    ("phrase", "exclusion"), [("all legumes", "legume"), ("any mushrooms", "mushroom")]
)
def test_a_quantifier_before_a_food_does_not_hide_it(
    builder: ProfileBuilder, phrase: str, exclusion: str
) -> None:
    assert build(builder, avoid=[phrase]).exclusions == {exclusion}


def test_a_food_listed_as_allergy_and_avoidance_is_read_once(builder: ProfileBuilder) -> None:
    profile = build(builder, allergies=["seafood"], avoid=["seafood"])
    assert profile.allergens == {"fish", "shellfish"}
    assert profile.exclusions == frozenset()


@pytest.mark.parametrize("phrase", ["Ketogenic diet", "low-carb plan"])
def test_a_diet_named_with_diet_or_plan_is_recognised(builder: ProfileBuilder, phrase: str) -> None:
    profile = build(builder, diets=[phrase])
    assert profile.diet == "low_carb"
    assert profile.ambiguities == ()


@pytest.mark.parametrize(
    ("request_words", "exclusions"),
    [
        ("nuts of any kind", {"tree nut", "peanut"}),
        ("red meat", {"meat"}),
        ("gluten", {"wheat", "barley", "rye", "oats"}),
        ("all legumes", {"legume"}),
    ],
)
def test_a_revision_request_to_avoid_maps_like_a_dislike(
    builder: ProfileBuilder, request_words: str, exclusions: set[str]
) -> None:
    assert builder.exclusions_for(request_words) == exclusions


@pytest.mark.parametrize(
    ("food", "allergens"),
    [
        ("peanut butter", {"peanut"}),
        ("a little cheese", {"milk"}),
        ("tree nuts", {"tree_nut"}),
        ("seafood", {"fish", "shellfish"}),
        ("kiwi", set()),
    ],
)
def test_a_loosening_names_the_allergy_its_food_belongs_to(
    builder: ProfileBuilder, food: str, allergens: set[str]
) -> None:
    assert builder.allergens_named(food) == allergens


def test_meals_named_as_all_the_client_eats_cover_the_day(builder: ProfileBuilder) -> None:
    profile = build(builder, meals=NO_MEALS | {"dinner": 7}, meals_per_day=1)
    assert profile.meal_slots == {"dinner": 7}
    assert profile.meals_cover_day
    assert profile.ambiguities == ()


def test_a_meal_count_without_the_meals_is_asked_about(builder: ProfileBuilder) -> None:
    profile = build(builder, meals_per_day=1)
    assert not profile.meals_cover_day
    [question] = profile.ambiguities
    assert "1 meal a day but not which" in question


def test_more_meals_named_than_counted_is_asked_about(builder: ProfileBuilder) -> None:
    profile = build(
        builder, meals=NO_MEALS | {"breakfast": 7, "lunch": 7, "dinner": 7}, meals_per_day=2
    )
    [question] = profile.ambiguities
    assert "2 meals a day but names breakfast, lunch and dinner" in question


@pytest.mark.parametrize("count", [None, 3])
def test_meals_not_planned_are_eaten_elsewhere_by_default(
    builder: ProfileBuilder, count: int | None
) -> None:
    # "Two of three meals planned" and "no count at all" leave the rest to other meals.
    profile = build(builder, meals=NO_MEALS | {"breakfast": 7, "dinner": 7}, meals_per_day=count)
    assert not profile.meals_cover_day
    assert profile.ambiguities == ()


def test_every_meal_type_planned_leaves_nothing_to_cover(builder: ProfileBuilder) -> None:
    # "All three meals plus a snack" plans the whole day; the flag would change nothing.
    every = {"breakfast": 7, "lunch": 7, "dinner": 7, "snack": 7}
    profile = build(builder, meals=every, meals_per_day=4)
    assert not profile.meals_cover_day
    assert profile.ambiguities == ()
