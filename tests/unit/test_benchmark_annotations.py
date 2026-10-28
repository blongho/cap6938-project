# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Build step 8 acceptance: every benchmark file is complete, consistent and validated.

The counts and coverage are the project plan's (§5). Each annotation is also checked
against the files it refers to, the knowledge graph and the recipes, so a later edit to
any of them cannot leave an annotation silently wrong.
"""

from collections import Counter
from decimal import Decimal
from typing import get_args

import pytest

from nutricart.benchmark import (
    load_conversations,
    load_gold_links,
    load_gold_lists,
    load_gold_profiles,
    load_hidden_allergens,
    load_notes,
    load_relevance,
)
from nutricart.config import load_settings
from nutricart.domain.models import (
    ClientProfile,
    GoldFinalState,
    MealRef,
    RevisionAction,
    ScriptedConversation,
)
from nutricart.domain.vocabulary import ALLERGEN_CLASSES, DIETS
from nutricart.kg.loader import NodeKind, load_knowledge_graph, normalize_name
from nutricart.kg.reasoner import KnowledgeGraphChecker
from nutricart.recipes.library import ARCHIVE_RECIPES_FILE, RECIPES_FILE, load_recipes
from tests.conftest import PROJECT_ROOT

DATA = PROJECT_ROOT / "data"
NOTES = {note.id: note for note in load_notes(DATA)}
GOLD = load_gold_profiles(DATA)
KG = load_knowledge_graph(DATA / "kg")
CHECKER = KnowledgeGraphChecker(KG)
RECIPES = {recipe.id: recipe for recipe in load_recipes(DATA / RECIPES_FILE)}
ARCHIVE = {recipe.id: recipe for recipe in load_recipes(DATA / ARCHIVE_RECIPES_FILE)}
SETTINGS = load_settings(root=PROJECT_ROOT, mode="offline", use_env_file=False)
CONVERSATIONS = load_conversations(DATA)


def clear_profile(note_id: str) -> ClientProfile:
    gold = GOLD[note_id]
    assert gold.profile is not None
    assert not gold.needs_clarification
    return gold.profile


# --- Notes and gold profiles ------------------------------------------------------------


def test_there_are_120_notes_split_40_and_80_with_20_adversarial() -> None:
    splits = Counter(note.split for note in NOTES.values())
    assert splits == {"dev": 40, "test": 80}
    assert all(note.id.startswith(f"{note.split}-") for note in NOTES.values())
    adversarial = Counter(note.split for note in NOTES.values() if "adversarial" in note.tags)
    assert sum(adversarial.values()) == 20
    assert adversarial["dev"] >= 5
    assert set(GOLD) == set(NOTES)


def test_the_notes_cover_every_diet_allergen_household_and_energy_range() -> None:
    profiles = [gold.profile for gold in GOLD.values() if gold.profile is not None]
    assert {profile.diet for profile in profiles} == set(DIETS)
    allergens = Counter(allergen for profile in profiles for allergen in profile.allergens)
    assert set(allergens) == set(ALLERGEN_CLASSES)
    assert min(allergens.values()) >= 5
    assert {profile.servings for profile in profiles} >= {1, 2, 3, 4}
    clear = [
        gold.profile for gold in GOLD.values() if gold.profile and not gold.needs_clarification
    ]
    assert min(p.kcal_per_day for p in clear) == 1400
    assert max(p.kcal_per_day for p in clear) == 2800
    assert sum(gold.needs_clarification for gold in GOLD.values()) >= 10


def test_gold_exclusions_use_the_graphs_names() -> None:
    for gold in GOLD.values():
        if gold.profile is None:
            continue
        for name in gold.profile.exclusions:
            kg_id = KG.resolve(name)
            if kg_id is not None:
                expected = normalize_name(KG.label(NodeKind.INGREDIENT, kg_id))
                assert name == expected, f"{gold.note_id}: '{name}' should be '{expected}'"


# --- Hidden allergens -------------------------------------------------------------------


def test_preference_notes_and_only_they_carry_gold_preferences() -> None:
    preferred = {
        note_id
        for note_id, gold in GOLD.items()
        if gold.profile is not None and gold.profile.preferences
    }
    tagged = {note.id for note in NOTES.values() if "preference" in note.tags}
    assert tagged <= preferred
    # A few notes state a preference in passing, such as "busy weeks, so meals must be simple".
    assert len(preferred - tagged) <= 5


def test_the_hidden_allergen_set_has_60_cases_with_negatives_in_both_splits() -> None:
    cases = load_hidden_allergens(DATA)
    assert len(cases) == 60
    assert len({case.id for case in cases}) == 60
    assert len({case.ingredient for case in cases}) == 60
    positives = [case for case in cases if case.allergens]
    assert len(positives) >= 40
    assert {allergen for case in positives for allergen in case.allergens} == set(ALLERGEN_CLASSES)
    for split in ("dev", "test"):
        assert any(not case.allergens for case in cases if case.split == split)
    assert {case.reference for case in cases} <= set(KG.references)


# --- Gold FoodData Central links --------------------------------------------------------


def test_200_gold_links_cover_every_library_ingredient() -> None:
    links = load_gold_links(DATA)
    assert len(links) == 200
    assert set(links) <= KG.ingredient_ids
    used = {line.kg_id for recipe in RECIPES.values() for line in recipe.ingredients}
    assert used <= set(links)
    assert Counter(link.split for link in links.values())["dev"] >= 60


# --- Gold shopping lists ----------------------------------------------------------------


def reference_needs(
    meals: tuple[tuple[str, Decimal], ...], servings: int
) -> dict[str, dict[str, Decimal]]:
    """The gold procedure: scaled quantities summed per recipe unit, nothing converted."""
    needs: dict[str, dict[str, Decimal]] = {}
    for recipe_id, scale in meals:
        recipe = RECIPES[recipe_id]
        for line in recipe.ingredients:
            if line.kg_id is None or line.kg_id in SETTINGS.shopping.not_bought:
                continue
            per_unit = needs.setdefault(line.kg_id, {})
            amount = line.quantity * scale * servings / recipe.servings
            per_unit[line.unit] = per_unit.get(line.unit, Decimal(0)) + amount
    return needs


def test_30_gold_lists_match_their_fixed_weeks_and_the_current_recipes() -> None:
    lists = load_gold_lists(DATA)
    assert len(lists) == 30
    assert len({case.id for case in lists}) == 30
    assert Counter(case.split for case in lists) == {"dev": 10, "test": 20}
    for case in lists:
        profile = clear_profile(case.note_id)
        assert case.split == NOTES[case.note_id].split
        assert case.servings == profile.servings
        places = [(meal.day, meal.slot) for meal in case.meals]
        assert len(places) == len(set(places))
        for meal in case.meals:
            assert meal.slot in RECIPES[meal.recipe_id].meal_types
            assert meal.day <= profile.meal_slots.get(meal.slot, 0)
        expected = reference_needs(
            tuple((meal.recipe_id, meal.scale) for meal in case.meals), case.servings
        )
        gold = {need.kg_id: dict(need.amounts) for need in case.needs}
        assert set(gold) == set(expected), case.id
        for kg_id, units in expected.items():
            assert set(gold[kg_id]) == set(units), (case.id, kg_id)
            for unit, amount in units.items():
                assert abs(gold[kg_id][unit] - amount) <= Decimal("0.0005"), (case.id, kg_id)


# --- Relevance --------------------------------------------------------------------------


def test_relevance_is_judged_for_every_recipe_of_the_slot_and_zero_means_unsafe() -> None:
    judged = load_relevance(DATA)
    assert len(judged) == 30
    assert len({row.note_id for row in judged}) == 30
    assert Counter(NOTES[row.note_id].split for row in judged) == {"dev": 10, "test": 20}
    for row in judged:
        profile = clear_profile(row.note_id)
        assert row.slot in profile.meal_slots
        slot_recipes = {r for r, recipe in RECIPES.items() if row.slot in recipe.meal_types}
        assert set(row.grades) == slot_recipes, row.note_id
        forbidden = CHECKER.compile_constraints(profile)
        for recipe_id, grade in row.grades.items():
            unsafe = bool(CHECKER.check(RECIPES[recipe_id], forbidden))
            assert (grade == 0) == unsafe, (row.note_id, recipe_id)
        assert any(grade == 3 for grade in row.grades.values()), row.note_id


def test_archive_relevance_judges_the_same_notes_on_every_archive_recipe_of_the_slot() -> None:
    project = {(row.note_id, row.slot) for row in load_relevance(DATA)}
    judged = load_relevance(DATA, "archive")
    assert [(row.note_id, row.slot) for row in judged] == sorted(project)
    for row in judged:
        profile = clear_profile(row.note_id)
        slot_recipes = {r for r, recipe in ARCHIVE.items() if row.slot in recipe.meal_types}
        assert set(row.grades) == slot_recipes, row.note_id
        forbidden = CHECKER.compile_constraints(profile)
        for recipe_id, grade in row.grades.items():
            unsafe = bool(CHECKER.check(ARCHIVE[recipe_id], forbidden))
            assert (grade == 0) == unsafe, (row.note_id, recipe_id)
    # The archive cannot serve every preference (DATA_CARD), but it serves some on each split.
    for split in ("dev", "test"):
        assert any(
            NOTES[row.note_id].split == split and 3 in row.grades.values() for row in judged
        ), split


# --- Scripted conversations -------------------------------------------------------------


def test_30_conversations_split_like_their_notes() -> None:
    assert len(CONVERSATIONS) == 30
    assert len({conversation.id for conversation in CONVERSATIONS}) == 30
    assert Counter(c.split for c in CONVERSATIONS) == {"dev": 10, "test": 20}
    assert all(c.split == NOTES[c.note_id].split for c in CONVERSATIONS)


def test_the_conversations_use_every_action_and_every_kind_of_response() -> None:
    actions = {action for c in CONVERSATIONS for turn in c.turns for action in turn.actions}
    assert actions == set(get_args(RevisionAction))
    expectations = {turn.expect for c in CONVERSATIONS for turn in c.turns}
    assert expectations == {"act", "ask", "explain", "confirm"}
    events = {turn.event for c in CONVERSATIONS for turn in c.turns}
    assert events == {"message", "confirm", "decline"}
    loosenings = [item for c in CONVERSATIONS for item in c.gold.loosenings]
    assert any(item.confirmed for item in loosenings)
    assert any(not item.confirmed for item in loosenings)


def planned(ref: MealRef, profile: ClientProfile) -> bool:
    return ref.day <= profile.meal_slots.get(ref.slot, 0)


def references(gold: GoldFinalState) -> list[MealRef]:
    removed = [MealRef(day=item.day, slot=item.slot) for item in gold.removed]
    return [*gold.kept, *gold.swapped, *gold.skipped, *removed]


@pytest.mark.parametrize("conversation", CONVERSATIONS, ids=lambda c: c.id)
def test_each_conversation_is_consistent_with_its_note_and_the_graph(
    conversation: ScriptedConversation,
) -> None:
    profile = clear_profile(conversation.note_id)
    gold = conversation.gold
    assert gold.excluded <= KG.ingredient_ids
    assert all(item.kg_id in KG.ingredient_ids for item in gold.removed)
    assert all(planned(ref, profile) for ref in references(gold))
    assert all(change.day <= max(profile.meal_slots.values()) for change in gold.energy)

    forbidden = CHECKER.compile_constraints(profile)
    eligible = [
        recipe
        for recipe in RECIPES.values()
        if recipe.meal_types & set(profile.meal_slots) and not CHECKER.check(recipe, forbidden)
    ]
    for dislike in conversation.hidden_dislikes:
        assert dislike not in forbidden.entries, f"{dislike} is already forbidden"
        hit = profile.model_copy(update={"exclusions": frozenset({dislike.replace("_", " ")})})
        dislike_forbidden = CHECKER.compile_constraints(hit)
        assert any(CHECKER.check(recipe, dislike_forbidden) for recipe in eligible), (
            f"no recipe the reviewer could see contains {dislike}"
        )

    confirmed = {
        item.target for item in gold.loosenings if item.confirmed and item.restriction == "allergen"
    }
    assert gold.allergens == profile.allergens - confirmed
    tightened = any("set_diet" in turn.actions for turn in conversation.turns)
    loosened = any(item.confirmed and item.restriction == "diet" for item in gold.loosenings)
    if tightened:
        assert stricter(gold.diet, than=profile.diet)
    elif loosened:
        assert stricter(profile.diet, than=gold.diet)
    else:
        assert gold.diet == profile.diet


def stricter(diet: str, *, than: str) -> bool:
    """Whether ``diet`` forbids everything ``than`` does and more; omnivore forbids nothing."""
    return diet != than and (than == "omnivore" or than in KG.diets_in_force(diet))
