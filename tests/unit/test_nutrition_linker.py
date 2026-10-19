# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The naive linker prefers the description that names the ingredient plainly, in raw form."""

import pytest

from nutricart.nutrition.linker import Linker, score, stem, words
from tests.support import ScriptedNutrients, hits


@pytest.mark.parametrize(
    ("word", "expected"),
    [
        ("bananas", "banana"),
        ("berries", "berry"),
        ("tomatoes", "tomato"),
        ("peaches", "peach"),
        ("glass", "glass"),
        ("hummus", "hummus"),
        ("oats", "oat"),
    ],
)
def test_stem_makes_plurals_singular(word: str, expected: str) -> None:
    assert stem(word) == expected


def test_words_are_lowercase_stems() -> None:
    assert words("Spices, Peppers (black)") == ("spice", "pepper", "black")


def test_a_description_missing_a_word_of_the_name_is_not_a_candidate() -> None:
    assert score("black pepper", "Peppers, sweet, red, raw", canned=False) is None


def scored(name: str, description: str, *, canned: bool = False) -> float:
    value = score(name, description, canned=canned)
    assert value is not None
    return value


def test_the_raw_form_beats_a_cooked_form() -> None:
    raw = scored("chickpea", "Chickpeas, mature seeds, raw")
    assert raw > scored("chickpea", "Chickpeas, mature seeds, cooked, boiled")


def test_canned_recipes_prefer_the_canned_food() -> None:
    raw = "Chickpeas, mature seeds, raw"
    canned = "Chickpeas, mature seeds, canned, drained solids"
    assert scored("chickpea", canned, canned=True) > scored("chickpea", raw, canned=True)
    assert scored("chickpea", raw) > scored("chickpea", canned)


def test_a_name_spread_over_segments_still_counts_as_the_head() -> None:
    assert scored("black pepper", "Spices, pepper, black") > 0.5


def test_fewer_extra_words_score_higher() -> None:
    plain = scored("milk", "Milk, whole, 3.25% milkfat")
    assert plain > scored("milk", "Milk, reduced fat, fluid, 2% milkfat, with added vitamin A")


def test_a_penalized_form_in_the_name_itself_is_not_penalized() -> None:
    dried = "Apricots, dried, sulfured"
    assert scored("dried apricot", dried) > scored("apricot", dried)


def linker(source: ScriptedNutrients, *, min_score: float = 0.4) -> Linker:
    return Linker(
        source, data_types=("SR Legacy", "Foundation"), search_limit=10, min_score=min_score
    )


def test_candidates_are_ranked_by_score_then_data_type_then_search_order() -> None:
    source = ScriptedNutrients(
        {
            "banana": hits(
                "banana",
                (3, "Bananas, raw", "Foundation"),
                (1, "Bananas, dehydrated, or banana powder"),
                (2, "Bananas, raw"),
                (4, "Plantains, raw"),
            )
        }
    )
    ranked = linker(source).candidates(("banana",), canned=False)
    assert [item.candidate.fdc_id for item in ranked] == [2, 3]


def test_aliases_are_searched_only_when_the_label_finds_nothing() -> None:
    source = ScriptedNutrients(
        {
            "scallion": hits("scallion", (1, "Onions, spring or scallions, raw")),
            "green onion": hits("green onion", (2, "Onions, green, raw")),
        }
    )
    ranked = linker(source).candidates(("scallion", "green onion"), canned=False)
    assert [item.candidate.fdc_id for item in ranked] == [1]
    assert source.calls == [("search", "scallion")]

    missing = ScriptedNutrients({"green onion": hits("green onion", (2, "Onions, green, raw"))})
    assert [
        i.candidate.fdc_id for i in linker(missing).candidates(("x", "green onion"), canned=False)
    ] == [2]


def test_hits_below_the_minimum_or_of_other_types_are_dropped() -> None:
    source = ScriptedNutrients(
        {"oat": hits("oat", (1, "Oats, raw", "Branded"), (2, "Cereals, oats, babyfood, cooked"))}
    )
    assert linker(source, min_score=0.5).candidates(("oat",), canned=False) == ()


def test_an_earlier_data_type_wins_over_a_better_score_in_a_later_one() -> None:
    source = ScriptedNutrients(
        {
            "almond butter": hits(
                "almond butter",
                (1, "Almond butter, creamy", "Foundation"),
                (2, "Nuts, almond butter, plain, without salt added"),
            )
        }
    )
    ranked = linker(source).candidates(("almond butter",), canned=False)
    assert [item.candidate.fdc_id for item in ranked] == [2, 1]
    assert ranked[0].score < ranked[1].score
