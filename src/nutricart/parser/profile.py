# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Turns what the model read from a note into a validated :class:`ClientProfile`.

This step is deterministic. Every word the note used is mapped through the knowledge graph,
so the language model never decides what counts as an allergen or which diet applies. When
a word is unclear, the mapping takes the stricter reading and records an ambiguity, and any
ambiguity makes the plan ask the dietitian before it proceeds.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Final, get_args

import networkx as nx
from pydantic import ValidationError

from nutricart.config import IntakeSettings
from nutricart.domain.errors import ParseError, validation_messages
from nutricart.domain.models import ClientProfile, IntakeExtraction, MacroTargets, MealType
from nutricart.kg.loader import KnowledgeGraph, NodeKind, normalize_name, term_key
from nutricart.recipes.tags import tags_in

_MISSING_FACTS = "The note is missing facts the plan needs. Add them and try again."
_OUT_OF_RANGE = "The note gives values NutriCart cannot plan for. Correct them and try again."
_FREE_SUFFIX = " free"
# Words a note adds after a diet's name: "ketogenic diet", "low-carb plan".
_DIET_SUFFIXES: Final = (" diet", " plan")
# How notes phrase an allergy around the food itself: "peanut allergy", "allergic to sesame".
_ALLERGY_WORDING: Final = re.compile(
    r"^(?:allergic to|allergy to|allergies to)\s+"
    r"|\s+(?:allergy|allergies|intolerance|intolerant|anaphylaxis)$"
)
# Detail in brackets, as in "tree nut allergy (cashew, walnut)": the food comes before it.
_DETAIL: Final = re.compile(r"\s*\([^)]*\)")
# A quantifier around a food, as in "all legumes", "a little cheese" or "nuts of any kind",
# adds nothing to which food it is.
_QUANTIFIER: Final = re.compile(
    r"^(?:all|any|every|most|some|a little|a bit of|a few)\s+|\s+of (?:any|every|all) kinds?$"
)


@dataclass
class _Reading:
    """Everything mapped so far, in the order the note gave it."""

    diets: list[str] = field(default_factory=list)
    allergens: set[str] = field(default_factory=set)
    exclusions: set[str] = field(default_factory=set)
    ambiguities: list[str] = field(default_factory=list)


class ProfileBuilder:
    """Maps one extraction onto the knowledge graph's vocabulary."""

    def __init__(self, kg: KnowledgeGraph, settings: IntakeSettings) -> None:
        """Index what the mapping needs from the graph.

        Args:
            kg: The validated knowledge graph.
            settings: Defaults for facts a note may leave out.
        """
        self._kg = kg
        self._settings = settings
        self._allergens_of: dict[str, set[str]] = {}
        for allergen, roots in kg.allergen_roots.items():
            for root in roots:
                self._allergens_of.setdefault(root, set()).add(allergen)
        self._diet_ids = sorted(set(kg.diet_terms.values()))

    def build(self, extraction: IntakeExtraction) -> ClientProfile:
        """Return the profile, with an ambiguity for every reading that needs a human.

        Raises:
            ParseError: The note lacks a daily energy target, or gives a value outside what
                the planner supports. ``errors`` names each field.
        """
        if extraction.kcal_per_day is None:
            raise ParseError(
                _MISSING_FACTS,
                errors={"kcal_per_day": ["The note gives no daily calorie target."]},
            )
        reading = _Reading()
        for phrase in extraction.diets:
            self._read_diet(phrase, reading)
        for phrase in extraction.allergies:
            self._read_allergy(phrase, reading)
        # A food the model lists both as an allergy and as one to avoid is one statement, read
        # once as the allergy.
        allergies = {term_key(phrase) for phrase in extraction.allergies}
        for phrase in extraction.avoid:
            if term_key(phrase) not in allergies:
                self._read_avoidance(phrase, reading)
        diet = self._choose_diet(reading)
        macro_targets = None
        if (macros := extraction.macros) is not None:
            try:
                macro_targets = MacroTargets.model_validate(macros.model_dump())
            except ValidationError:
                total = macros.protein_pct + macros.fat_pct + macros.carb_pct
                reading.ambiguities.append(
                    f"The macronutrient split adds up to {total}%, not 100%. "
                    "It is ignored until the note corrects it."
                )
        meal_slots, meals_cover_day = self._meal_slots(extraction, reading)
        try:
            return ClientProfile(
                servings=extraction.servings or self._settings.default_servings,
                kcal_per_day=extraction.kcal_per_day,
                diet=diet,  # type: ignore[arg-type]  # a diet id from the graph
                allergens=frozenset(reading.allergens),  # type: ignore[arg-type]
                exclusions=frozenset(reading.exclusions),
                meal_slots=meal_slots,
                meals_cover_day=meals_cover_day,
                macro_targets=macro_targets,
                # A like that names no tag says nothing the planner can rank by, so it is
                # dropped rather than asked about: preferences never make a plan less safe.
                preferences=frozenset(tag for like in extraction.likes for tag in tags_in(like)),
                ambiguities=tuple(reading.ambiguities),
            )
        except ValidationError as exc:
            raise ParseError(
                _OUT_OF_RANGE, errors=validation_messages(exc, whole="profile")
            ) from None

    def exclusions_for(self, phrase: str) -> frozenset[str]:
        """The exclusions that avoiding ``phrase`` adds, read as a note's dislike is.

        A diet word adds its diet's root ingredients, so "gluten" excludes wheat, barley, rye
        and oats. An unknown word is kept as written; the checker matches it in lines.
        """
        reading = _Reading()
        self._read_avoidance(phrase, reading)
        for diet in reading.diets:
            reading.exclusions.update(self._name(root) for root in self._roots(diet))
        return frozenset(reading.exclusions)

    def allergens_named(self, phrase: str) -> frozenset[str]:
        """Every allergen class a food named in a request belongs to.

        This identifies which allergy a request is about, such as "peanut butter" for the
        peanut allergy, so it follows the food up the graph to every class it reaches.
        """
        bare = _ALLERGY_WORDING.sub("", _DETAIL.sub("", normalize_name(phrase)).strip())
        food = _QUANTIFIER.sub("", bare) or phrase
        if (meanings := self._kg.ambiguous_terms.get(term_key(food))) is not None:
            return frozenset(meanings)
        if (ingredient := self._kg.resolve(food)) is None:
            return frozenset()
        reached = {ingredient, *nx.descendants(self._kg.composition, ingredient)}
        return frozenset(a for node in reached for a in self._allergens_of.get(node, ()))

    def _read_diet(self, phrase: str, reading: _Reading) -> None:
        key = term_key(phrase)
        for suffix in _DIET_SUFFIXES:
            if key not in self._kg.diet_terms and key.endswith(suffix):
                key = key.removesuffix(suffix)
        if (diet := self._kg.diet_terms.get(key)) is not None:
            reading.diets.append(diet)
        elif key.endswith(_FREE_SUFFIX):
            # "Dairy-free" names a food to avoid rather than a diet.
            self._read_avoidance(key.removesuffix(_FREE_SUFFIX), reading)
        else:
            labels = ", ".join(self._kg.label(NodeKind.DIET, d) for d in self._diet_ids)
            reading.ambiguities.append(
                f"NutriCart does not know the diet '{phrase}'. Choose one of: {labels}."
            )

    def _read_allergy(self, phrase: str, reading: _Reading) -> None:
        food = phrase
        if term_key(phrase) not in self._kg.diet_terms:
            # A whole diet phrase such as "gluten sensitivity" keeps its meaning; otherwise the
            # wording and bracketed detail around the food are dropped, so "peanut allergy"
            # and "tree nut allergy (cashew, walnut)" read as "peanut" and "tree nut".
            bare = _DETAIL.sub("", normalize_name(phrase)).strip()
            food = _ALLERGY_WORDING.sub("", bare) or phrase
        key = term_key(food)
        if (meanings := self._kg.ambiguous_terms.get(key)) is not None:
            reading.allergens.update(meanings)
            labels = _join(self._kg.label(NodeKind.ALLERGEN, a).lower() for a in meanings)
            every = "Both" if len(meanings) == 2 else "All of them"
            reading.ambiguities.append(
                f"'{phrase}' can mean {labels}. {every} are excluded until the note says which."
            )
        elif (diet := self._kg.diet_terms.get(key)) is not None and self._has_rules(diet):
            # "Gluten" or "celiac" given as an allergy means the gluten-free diet.
            reading.diets.append(diet)
        elif (ingredient := self._kg.resolve(food)) is not None:
            if allergens := self._allergens_of.get(ingredient):
                reading.allergens.update(allergens)
            else:
                reading.exclusions.add(self._name(ingredient))
        else:
            reading.exclusions.add(normalize_name(food))
            reading.ambiguities.append(
                f"NutriCart does not recognise the allergy '{phrase}', so it can only exclude "
                "ingredients with that name. List the specific foods to avoid."
            )

    def _read_avoidance(self, phrase: str, reading: _Reading) -> None:
        phrase = _QUANTIFIER.sub("", normalize_name(phrase)) or phrase
        key = term_key(phrase)
        if (meanings := self._kg.ambiguous_terms.get(key)) is not None:
            # A dislike of "nuts" covers every kind, so nothing needs asking.
            reading.exclusions.update(
                self._name(root)
                for allergen in meanings
                for root in self._kg.allergen_roots[allergen]
            )
        elif (diet := self._kg.diet_terms.get(key)) is not None:
            reading.diets.append(diet)
        elif (ingredient := self._kg.resolve(phrase)) is not None:
            reading.exclusions.add(self._name(ingredient))
        else:
            # The checker still enforces an unknown name by matching it in ingredient lines.
            reading.exclusions.add(normalize_name(phrase))

    def _choose_diet(self, reading: _Reading) -> str:
        """Pick one diet and fold the ingredient rules of any others into exclusions.

        A profile has one diet. A diet included by another (vegetarian within vegan) adds
        nothing. A diet without ingredient rules, such as low-carb, is kept as the diet
        because the nutrition verifier enforces it. Otherwise the diet with the most
        ingredient rules is kept, so the choice never depends on the order the note used.
        The others become exclusions of their root ingredients, which the reasoner expands as
        usual.
        """
        named = list(dict.fromkeys(reading.diets))
        kept = [
            diet
            for diet in named
            if not any(other != diet and diet in self._kg.diets_in_force(other) for other in named)
        ]
        if len(kept) > 1:
            kept = [diet for diet in kept if diet != self._settings.default_diet]
        if not kept:
            return self._settings.default_diet
        targets = [diet for diet in kept if not self._has_rules(diet)]
        if len(targets) > 1:
            reading.ambiguities.append(
                "NutriCart plans one diet at a time. Choose between "
                f"{_join(self._kg.label(NodeKind.DIET, d) for d in targets)}."
            )
        if targets:
            primary = targets[0]
        else:
            primary = min(kept, key=lambda diet: (-len(self._roots(diet)), diet))
        for diet in kept:
            if diet != primary:
                reading.exclusions.update(self._name(root) for root in self._roots(diet))
        return primary

    def _meal_slots(
        self, extraction: IntakeExtraction, reading: _Reading
    ) -> tuple[dict[MealType, int], bool]:
        """The meals to plan, and whether they are all the client eats in a day.

        A note that names no meal gets the default meals, which leave the rest of the day to
        meals eaten elsewhere. A note that says how many meals a day the client eats, and names
        that many, plans those meals for the whole day. One that names none, or more than it
        counts, is asked about rather than guessed. When every meal type is planned, no meal
        is eaten elsewhere and the flag changes nothing, so it is left false: one profile, one
        form.
        """
        stated = {slot: getattr(extraction.meals, slot) for slot in get_args(MealType)}
        named = {slot: days for slot, days in stated.items() if days}
        defaults = dict(self._settings.default_meal_slots)
        count = extraction.meals_per_day
        if count is None or count < 1:
            return named or defaults, False
        meals = f"{count} meal{'' if count == 1 else 's'} a day"
        if not named:
            which = "Which meal" if count == 1 else "Which meals"
            reading.ambiguities.append(
                f"The note says the client eats {meals} but not which. {which} should be planned?"
            )
            return defaults, False
        if len(named) > count:
            reading.ambiguities.append(
                f"The note says the client eats {meals} but names {_and(list(named))}. "
                "Which should be planned?"
            )
            return named, False
        return named, len(named) == count and len(named) < len(stated)

    def _roots(self, diet: str) -> frozenset[str]:
        """Root ingredients the diet and every diet it includes forbid."""
        return frozenset(
            root
            for included in self._kg.diets_in_force(diet)
            for root in self._kg.diet_roots[included]
        )

    def _has_rules(self, diet: str) -> bool:
        return bool(self._roots(diet))

    def _name(self, ingredient: str) -> str:
        return normalize_name(self._kg.label(NodeKind.INGREDIENT, ingredient))


def _join(labels: Iterable[str]) -> str:
    items = list(labels)
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} or {items[-1]}"


def _and(items: list[str]) -> str:
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} and {items[-1]}"
