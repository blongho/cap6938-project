# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The archive library: open-recipe-archive at a pinned commit, imported by a fixed rule.

The archive is a second recipe library used only for evaluation (ADR-023). No recipe in it
is picked or edited by hand: ``data/recipes/archive/rules.yaml`` decides everything, and a
recipe is kept only when all four rules hold:

1. Every ingredient line yields a quantity, a measure and a name. Historical measures are
   converted into the library's closed unit set ("a quart" is 946 ml). Water may go without
   a quantity and is left out; salt and pepper without one become a pinch.
2. Every name resolves to a knowledge-graph ingredient, historical synonyms included.
3. A title rule assigns a meal type, read only from the dish itself: what follows "for" or
   "to serve with" names what an accompaniment goes with, not a meal. Every meat, poultry or
   seafood the title names is listed, as itself or a kind of it, so a "Chicken Curry" whose
   source lists only the sauce is not planned, priced and counted as onions in ghee.
4. The nutrient table weighs every line, so the recipe can be planned, and the recipe states
   a yield or one is estimated from its energy.

Every ingredient and unit the recipes that pass rules 1 to 3 use is written to
``needs.json``. The nutrient table links and weighs them when it can (ADR-047), so rule 4
keeps more recipes after the table is rebuilt and the import run again.

The importer reports how many recipes each rule dropped, and which names and quantity-less
lines dropped the most, so the knowledge graph can grow from evidence. The source files are
downloaded once into the gitignored cache, checked against committed SHA-256 sums, and never
executed: they are read as JSON lines only. Run it with ``uv run nox -s archive``.
"""

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_EVEN, Decimal
from fractions import Fraction
from pathlib import Path
from typing import Annotated, Final, Literal

import httpx
import networkx as nx
from pydantic import Field, HttpUrl, StringConstraints, ValidationError

from nutricart.config import ArchiveSettings, load_settings
from nutricart.domain.errors import ConfigError, validation_messages
from nutricart.domain.models import (
    FrozenModel,
    IngredientLine,
    IngredientNutrition,
    MealType,
    Recipe,
    RecipeProvenance,
)
from nutricart.kg.loader import KnowledgeGraph, load_knowledge_graph
from nutricart.nutrition.table import NUTRITION_FILE, load_nutrition_table
from nutricart.nutrition.units import MILLILITRES
from nutricart.recipes.library import ARCHIVE_RECIPES_FILE, render_recipes
from nutricart.yamlio import read_mapping

# Relative to the data directory.
ARCHIVE_DIR: Final = Path("recipes/archive")
RULES_FILE: Final = ARCHIVE_DIR / "rules.yaml"
MANIFEST_FILE: Final = ARCHIVE_DIR / "manifest.json"
RECIPES_FILE: Final = ARCHIVE_RECIPES_FILE
REPORT_FILE: Final = ARCHIVE_DIR / "report.json"
NEEDS_FILE: Final = ARCHIVE_DIR / "needs.json"
CACHE_DIR: Final = Path("cache/archive")

_RAW_HOST: Final = "https://raw.githubusercontent.com"
_PAGE_HOST: Final = "https://github.com"
_INVALID: Final = "The archive rules are invalid. Each entry in errors names a field."
_MB: Final = 1024 * 1024
_ID_PREFIX: Final = "ar"
_ID_SLUG: Final = 48
_ID_HASH: Final = 6
_NAME_MAX: Final = 80
_TEXT_MAX: Final = 200
_THOUSANDTH: Final = Decimal("0.001")
_TOP: Final = 100
# A method is read clause by clause, so an amount is never taken from a neighbouring clause.
_SENTENCE: Final = re.compile(r"\.(?!\d)|[;!?]")
_CLAUSE: Final = re.compile(r"[:,()]")
# Words before an ingredient's name that may hold its amount and measure.
_WINDOW: Final = 8
_VOLUME: Final = frozenset(MILLILITRES)

DropReason = Literal[
    "no ingredient list",
    "a line without a quantity",
    "an unknown ingredient",
    "no meal type",
    "a main food the title names is not listed",
    "an ingredient the nutrient table cannot weigh",
    "an invalid record",
]

Word = Annotated[str, StringConstraints(strip_whitespace=True, to_lower=True, min_length=1)]


class ArchiveSource(FrozenModel):
    """The pinned source: a GitHub repository, a commit and its license."""

    repository: Annotated[str, StringConstraints(pattern=r"^[\w.-]+/[\w.-]+$")]
    commit: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}$")]
    license: Annotated[str, StringConstraints(min_length=1)]


class Measure(FrozenModel):
    """Words for one historical measure and what it is in the library's units."""

    words: tuple[Word, ...] = Field(min_length=1)
    unit: Annotated[str, StringConstraints(min_length=1)]
    factor: Annotated[Decimal, Field(gt=0)]
    only_for: frozenset[str] = frozenset()


class MealRule(FrozenModel):
    """Title words that assign a meal type, or drop the recipe when ``meal_type`` is null."""

    id: Annotated[str, StringConstraints(min_length=1)]
    meal_type: MealType | None
    words: tuple[Word, ...] = Field(min_length=1)


class ServingBounds(FrozenModel):
    """The smallest and largest estimated yield."""

    min: Annotated[int, Field(ge=1)]
    max: Annotated[int, Field(ge=1)]


class WithoutQuantity(FrozenModel):
    """Ingredients a line may name without a quantity: left out, or taken as a pinch."""

    omitted: frozenset[str] = frozenset()
    pinch: frozenset[str] = frozenset()


class ArchiveRules(FrozenModel):
    """The whole selection rule, as committed in ``rules.yaml``."""

    source: ArchiveSource
    collections: tuple[Annotated[str, StringConstraints(pattern=r"^[a-z0-9-]+$")], ...] = Field(
        min_length=1
    )
    reference_kcal: dict[MealType, Annotated[int, Field(gt=0)]]
    servings: ServingBounds
    measures: tuple[Measure, ...] = Field(min_length=1)
    size_words: tuple[Word, ...] = ()
    descriptors: frozenset[Word] = frozenset()
    without_quantity: WithoutQuantity
    quantities_from_method: bool = False
    vague_words: frozenset[Word] = frozenset()
    relative_words: tuple[Annotated[str, StringConstraints(min_length=1)], ...] = ()
    meal_types: tuple[MealRule, ...] = Field(min_length=1)
    accompaniment_words: tuple[Word, ...] = ()
    main_foods: tuple[Word, ...] = ()


def load_rules(path: Path) -> ArchiveRules:
    """Read and validate the rules.

    Raises:
        ConfigError: The file is missing or does not match the schema.
    """
    raw = read_mapping(path, shown=path.name, message=_INVALID)
    try:
        return ArchiveRules.model_validate(raw)
    except ValidationError as exc:
        raise ConfigError(_INVALID, errors=validation_messages(exc)) from None


# --- Rule 1: quantities and measures ---------------------------------------------------------

_UNICODE_FRACTIONS: Final = {"½": "1/2", "¼": "1/4", "¾": "3/4", "⅓": "1/3", "⅔": "2/3", "⅛": "1/8"}
_NUMBER_WORDS: Final[dict[str, int]] = {
    "a": 1,
    "an": 1,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "fifteen": 15,
    "twenty": 20,
}
_PARTS: Final[tuple[tuple[re.Pattern[str], Fraction], ...]] = tuple(
    (re.compile(pattern), value)
    for pattern, value in (
        (r"^(?:one and a half|one and one half)\s+", Fraction(3, 2)),
        (r"^(?:half an?|a half|one half)\s+", Fraction(1, 2)),
        (r"^(?:a |one )?quarter of an?\s+", Fraction(1, 4)),
        (r"^three quarters of an?\s+", Fraction(3, 4)),
        (r"^(?:a |one )?third of an?\s+", Fraction(1, 3)),
    )
)
_FRACTION_WORDS: Final = {
    "half": Fraction(1, 2),
    "quarter": Fraction(1, 4),
    "third": Fraction(1, 3),
}
_MIXED: Final = re.compile(r"^(\d+)\s+(\d+)/(\d+)\s*")
_SLASH: Final = re.compile(r"^(\d+)/(\d+)\s*")
_RANGE: Final = re.compile(r"^(\d+(?:\.\d+)?)\s*(?:-|to|or)\s*\d+(?:\.\d+)?\s+")
_DECIMAL: Final = re.compile(r"^(\d+(?:\.\d+)?)\s*")
_WORD_NUMBER: Final = re.compile(
    r"^("
    + "|".join(_NUMBER_WORDS)
    + r")(?:\s+and (?:a|one) (half|quarter|third))?\s+(?:or (?:"
    + "|".join(_NUMBER_WORDS)
    + r")\s+)?"
)
_OR_MORE: Final = re.compile(r"^,?\s*or (?:more|less|so)\s*,?\s*")
_OF: Final = re.compile(r"^of\s+")
_PARENTHESES: Final = re.compile(r"\([^)]*\)")
_CUT: Final = re.compile(r",|;|:| or | to taste| for | if | as | according ")
_SALT_AND_PEPPER: Final = re.compile(r"^salt and (?:black |white )?pepper$")


def parse_quantity(text: str) -> tuple[Fraction | None, str]:
    """The leading quantity of a lower-cased line and the rest, or ``None`` and the line.

    Reads digits ("1 1/2", "3/4", "2.5", "½"), the low end of a range ("2 to 3"), number
    words ("seven", "a", "two and a half") and fractions in words ("half a", "a quarter of a").
    """
    for symbol, fraction in _UNICODE_FRACTIONS.items():
        text = text.replace(symbol, f" {fraction}")
    text = text.strip()
    if match := _MIXED.match(text):
        whole, numerator, denominator = (int(group) for group in match.groups())
        return whole + Fraction(numerator, denominator), text[match.end() :]
    if match := _SLASH.match(text):
        return Fraction(int(match[1]), int(match[2])), text[match.end() :]
    if match := _RANGE.match(text):
        return Fraction(match[1]), text[match.end() :]
    if match := _DECIMAL.match(text):
        return Fraction(match[1]), text[match.end() :]
    for pattern, value in _PARTS:
        if match := pattern.match(text):
            return value, text[match.end() :]
    if match := _WORD_NUMBER.match(text):
        value = Fraction(_NUMBER_WORDS[match[1]]) + _FRACTION_WORDS.get(match[2] or "", 0)
        return value, text[match.end() :]
    return None, text


@dataclass(frozen=True, slots=True)
class ParsedLine:
    """One ingredient line in the library's terms."""

    raw: str
    name: str
    kg_id: str
    quantity: Decimal
    unit: str


@dataclass(frozen=True, slots=True)
class LineProblem:
    """Why a line could not be used: no quantity, or a name the graph does not know."""

    reason: Literal["quantity", "unknown"]
    name: str
    kg_id: str | None = None


class LineParser:
    """Reads archive ingredient lines with the committed measures and the knowledge graph."""

    def __init__(
        self, rules: ArchiveRules, kg: KnowledgeGraph, countable: frozenset[str] = frozenset()
    ) -> None:
        """Compile the rules' word lists into patterns, longest words first.

        ``countable`` names the ingredients the nutrient table weighs by the piece: only they
        may take a bare count from a method ("an onion", not "a good beef stock").
        """
        self._kg = kg
        self._rules = rules
        self._countable = countable
        entries = sorted(
            ((word, measure) for measure in rules.measures for word in measure.words),
            key=lambda entry: -len(entry[0]),
        )
        self._measures = tuple(measure for _, measure in entries)
        self._measure = re.compile(
            "^(?:"
            + "|".join(
                f"(?P<m{i}>{_phrase(word)}(?:e?s)?\\.?)" for i, (word, _) in enumerate(entries)
            )
            + r")(?=\s|$|,|;)"
        )
        sizes = sorted(rules.size_words, key=len, reverse=True)
        self._size = re.compile(r"^(?:(?:" + "|".join(_phrase(w) for w in sizes) + r")\s+)*")

    def parse(self, raw_line: str) -> tuple[ParsedLine, ...] | LineProblem:
        """The library lines one archive line yields, possibly none, or why it yields none."""
        raw = raw_line.strip().lstrip("-*• ").strip()
        text = " ".join(raw.lower().replace("-", " ").split())
        quantity, rest = parse_quantity(text)
        rest = self._size.sub("", _OR_MORE.sub("", rest))
        measure: Measure | None = None
        if match := self._measure.match(rest):
            index = next(int(key[1:]) for key, value in match.groupdict().items() if value)
            measure = self._measures[index]
            after = _OR_MORE.sub("", rest[match.end() :])
            name, kg_id = self._name(after)
            if measure.only_for and kg_id not in measure.only_for:
                measure = None
                name, kg_id = self._name(rest)
        else:
            name, kg_id = self._name(rest)
        if quantity is None and measure is None:
            return self._without_quantity(raw, _clean(rest), name, kg_id)
        if kg_id is None:
            return LineProblem("unknown", name)
        factor = measure.factor if measure is not None else Decimal(1)
        amount = _decimal(quantity if quantity is not None else Fraction(1)) * factor
        return (
            ParsedLine(
                raw=raw[:_TEXT_MAX],
                name=name[:_NAME_MAX],
                kg_id=kg_id,
                quantity=amount.quantize(_THOUSANDTH, rounding=ROUND_HALF_EVEN),
                unit=measure.unit if measure is not None else "piece",
            ),
        )

    def from_method(self, problem: LineProblem, raw_line: str, method: str) -> ParsedLine | None:
        """The amount of a line without one, read from where the method states it, if it does.

        Both the line and the method must name the ingredient itself, with no other word
        dropped, so "yolks of two eggs" never becomes two eggs. The method is read clause by
        clause. Where it names the ingredient, the longest phrase ending with it that starts
        with an explicit amount ("half a dozen cloves") must parse to the same ingredient.
        A vague amount ("a little sugar", "a layer of sugar") or a relative one ("a pint of
        wine to each pint") gives none, and so does an ingredient the method names without
        an amount.
        """
        if problem.reason != "quantity" or problem.kg_id is None:
            return None
        line = " ".join(raw_line.strip().lstrip("-*• ").lower().replace("-", " ").split())
        # A line that names a use ("butter for greasing") may share its ingredient with an
        # amount the method gives for another use.
        if " for " in f" {line} " or not self._names_only(problem.name, self._name_text(line)):
            return None
        target = problem.name.split()
        clauses = (
            clause
            for sentence in _SENTENCE.split(method.lower().replace("-", " "))
            if not self._relative(sentence.split())
            for clause in _CLAUSE.split(sentence)
        )
        for clause in clauses:
            words = clause.split()
            for end in range(len(target), len(words) + 1):
                if words[end - len(target) : end] != target:
                    continue
                if (found := self._amount_before(words, end, len(target), problem)) is not None:
                    raw = raw_line.strip().lstrip("-*• ").strip()
                    return ParsedLine(
                        raw=f"{raw} [amount from the method: {found[0]}]"[:_TEXT_MAX],
                        name=found[1].name,
                        kg_id=problem.kg_id,
                        quantity=found[1].quantity,
                        unit=found[1].unit,
                    )
        return None

    def _amount_before(
        self, words: Sequence[str], end: int, size: int, problem: LineProblem
    ) -> tuple[str, ParsedLine] | None:
        """The longest phrase ending at ``end`` that states an amount of the ingredient."""
        for start in range(max(end - size - _WINDOW, 0), end - size):
            phrase = " ".join(words[start:end])
            quantity, rest = parse_quantity(phrase)
            if quantity is not None and start and words[start - 1] == "of":
                # A part of the food ("the juice of half a lemon"), so no shorter amount
                # ("a lemon") may stand in for it either.
                return None
            first = rest.split()[:1]
            if quantity is None or (first and first[0] in self._rules.vague_words):
                continue
            parsed = self.parse(f"- {phrase}")
            if (
                isinstance(parsed, tuple)
                and [item.kg_id for item in parsed] == [problem.kg_id]
                and self._names_only(parsed[0].name, self._name_text(phrase))
                and (
                    self._has_measure(rest)
                    or (problem.kg_id in self._countable and self._bare(parsed[0].name, rest))
                )
            ):
                return phrase, parsed[0]
        return None

    def _has_measure(self, rest: str) -> bool:
        return self._measure.match(self._size.sub("", _OR_MORE.sub("", rest))) is not None

    def _bare(self, name: str, rest: str) -> bool:
        """Whether a bare count counts the food itself ("a large onion"), not a dish of it."""
        return self._size.sub("", rest).split() == name.split()

    def _name_text(self, text: str) -> str:
        """What follows a line's amount, size words and measure: where its name is read."""
        _, rest = parse_quantity(text)
        rest = self._size.sub("", _OR_MORE.sub("", rest))
        if match := self._measure.match(rest):
            index = next(int(key[1:]) for key, value in match.groupdict().items() if value)
            after = _OR_MORE.sub("", rest[match.end() :])
            # A measure for some foods only, such as a clove of garlic, is no measure of others.
            only = self._measures[index].only_for
            if not only or self._name(after)[1] in only:
                return after
        return rest

    def _names_only(self, name: str, text: str) -> bool:
        """Whether ``text`` is the name and nothing more, size words and descriptors aside."""
        ignored = self._rules.descriptors | set(self._rules.size_words)
        return [w for w in _clean(text).split() if w not in ignored] == [
            w for w in name.split() if w not in ignored
        ]

    def _relative(self, sentence: Sequence[str]) -> bool:
        """Whether a sentence states amounts as a ratio ("3/4 pound sugar to 1 pound citron")."""
        text = f" {' '.join(sentence)} "
        if any(f" {words} " in text for words in self._rules.relative_words):
            return True
        return any(
            word == "to" and parse_quantity(" ".join(sentence[i + 1 : i + 4]))[0] is not None
            for i, word in enumerate(sentence)
        )

    def _without_quantity(
        self, raw: str, cleaned: str, name: str, kg_id: str | None
    ) -> tuple[ParsedLine, ...] | LineProblem:
        allowed = self._rules.without_quantity
        if kg_id in allowed.omitted:
            return ()
        pinch = [kg_id] if kg_id in allowed.pinch else []
        if _SALT_AND_PEPPER.match(cleaned):
            pinch = ["salt", "black_pepper"]
        if not pinch or not all(item in allowed.pinch for item in pinch):
            return LineProblem("quantity", name or raw.lower(), kg_id)
        return tuple(
            ParsedLine(
                raw=raw[:_TEXT_MAX],
                name=item.replace("_", " "),
                kg_id=item,
                quantity=Decimal(1),
                unit="pinch",
            )
            for item in pinch
            if item is not None
        )

    def _name(self, text: str) -> tuple[str, str | None]:
        """The cleaned name and its ingredient: the whole name, a shorter tail, or its core.

        A tail counts only when none of the words dropped before it names an ingredient, so
        "pippin apples" finds apple but "anchovy cream" is not read as cream alone, and
        "buttered toast" is not read as bread: either would hide an allergen.
        """
        words = _clean(text).split()
        for start in range(len(words)):
            candidate = " ".join(words[start:])
            if start and any(self._names_ingredient(word) for word in words[:start]):
                break
            if (kg_id := self._kg.resolve(candidate, historical=True)) is not None:
                return candidate, kg_id
        core = " ".join(word for word in words if word not in self._rules.descriptors)
        if core and (kg_id := self._kg.resolve(core, historical=True)) is not None:
            return core, kg_id
        return " ".join(words), None

    def _names_ingredient(self, word: str) -> bool:
        """Whether a word is an ingredient, or one made into an adjective: "buttered"."""
        forms = (word, word[:-2], word[:-1]) if word.endswith("ed") else (word,)
        return any(self._kg.resolve(form, historical=True) is not None for form in forms if form)


def _clean(text: str) -> str:
    """The name part of a line: no parentheses, nothing after a comma or an "or", no "of"."""
    return _OF.sub("", _CUT.split(_PARENTHESES.sub(" ", text))[0].strip())


def _phrase(words: str) -> str:
    return r"\s+".join(re.escape(word) for word in words.split())


def _decimal(value: Fraction) -> Decimal:
    return Decimal(value.numerator) / Decimal(value.denominator)


# --- Rule 3: meal types; rule 4: yields ------------------------------------------------------


def dish_title(title: str, rules: ArchiveRules) -> str:
    """The title in lower-case words, cut where it starts naming what the dish goes with."""
    text = " ".join(re.sub(r"[^a-z ]", " ", title.lower().replace("-", " ")).split())
    for word in rules.accompaniment_words:
        text = re.split(rf"\b{_phrase(word)}\b", text, maxsplit=1)[0].strip()
    return text


def meal_rule(title: str, rules: ArchiveRules) -> tuple[str, MealType | None] | None:
    """The first title rule that matches, as ``rule:word`` and its meal type, or ``None``."""
    text = dish_title(title, rules)
    for rule in rules.meal_types:
        for word in rule.words:
            if re.search(rf"\b{_phrase(word)}(?:e?s)?\b", text):
                return f"{rule.id}:{word}", rule.meal_type
    return None


def main_foods(rules: ArchiveRules, kg: KnowledgeGraph) -> dict[str, str]:
    """Each main-food title word and the ingredient it names.

    Raises:
        ConfigError: A word names no ingredient, so the rule could never hold.
    """
    found = {word: kg.resolve(word, historical=True) for word in rules.main_foods}
    unknown = sorted(word for word, kg_id in found.items() if kg_id is None)
    if unknown:
        raise ConfigError(_INVALID, errors={"main_foods": [f"Unknown ingredient: {unknown[0]}."]})
    return {word: kg_id for word, kg_id in found.items() if kg_id is not None}


def unlisted_main_foods(
    title: str,
    kg_ids: Iterable[str],
    foods: Mapping[str, str],
    rules: ArchiveRules,
    kg: KnowledgeGraph,
) -> tuple[str, ...]:
    """The main foods the dish title names that no listed ingredient is, or is a kind of.

    A food after "without" is not named, and foods joined by "or" are alternatives: "Veal or
    Mutton Broth" needs only one of them.
    """
    text = re.sub(r"\bwithout\s+\w+", " ", dish_title(title, rules))
    listed = frozenset(kg_ids)
    unmet: list[set[str]] = []
    for choice in re.split(r"\bor\b", text):
        named = {
            food
            for word, food in foods.items()
            if re.search(rf"\b{_phrase(word)}(?:e?s)?\b", choice)
        }
        if named:
            unmet.append(
                {
                    food
                    for food in named
                    if not any(_is_kind_of(kg.composition, kg_id, food) for kg_id in listed)
                }
            )
    if not unmet or any(not missing for missing in unmet):
        return ()
    return tuple(sorted(set().union(*unmet)))


def _is_kind_of(composition: "nx.DiGraph[str]", kg_id: str, food: str) -> bool:
    if kg_id == food:
        return True
    return kg_id in composition and food in composition and nx.has_path(composition, kg_id, food)


_STATED: Final = (
    re.compile(
        r"\b(?:serves|will serve|sufficient for|enough for|for)\s+(\w+)(?:\s+or\s+\w+)?\s+"
        r"(?:persons|people|guests)\b"
    ),
    re.compile(r"\b(\w+)\s+(?:servings|portions)\b"),
)
_STATED_MAX: Final = 50


def stated_servings(text: str) -> int | None:
    """A yield the recipe states ("for six persons", "4 servings"), or ``None``."""
    lowered = text.lower()
    for pattern in _STATED:
        for match in pattern.finditer(lowered):
            word = match[1]
            count = int(word) if word.isdigit() else _NUMBER_WORDS.get(word)
            if count is not None and 1 <= count <= _STATED_MAX:
                return count
    return None


def line_grams(line: ParsedLine, table: Mapping[str, IngredientNutrition]) -> Decimal | None:
    """The line's weight, or ``None`` when the nutrient table cannot weigh it.

    A unit the table weighs is used directly. Another volume unit is converted through any
    volume weight of the same ingredient, so a cup of flour is weighed from its tablespoon.
    """
    row = table.get(line.kg_id)
    if row is None:
        return None
    if line.unit == "g":
        return line.quantity
    if line.unit in row.unit_weights:
        return line.quantity * row.unit_weights[line.unit].grams
    if line.unit in _VOLUME:
        known = next((unit for unit in sorted(row.unit_weights) if unit in _VOLUME), None)
        if known is not None:
            per_ml = row.unit_weights[known].grams / MILLILITRES[known]
            return line.quantity * MILLILITRES[line.unit] * per_ml
    return None


def line_kcal(line: ParsedLine, table: Mapping[str, IngredientNutrition]) -> Decimal | None:
    """The line's energy, or ``None`` when the nutrient table cannot weigh it."""
    grams = line_grams(line, table)
    if grams is None:
        return None
    return grams * table[line.kg_id].per_100g.kcal / 100


def estimate_servings(
    lines: Sequence[ParsedLine],
    meal_type: MealType,
    table: Mapping[str, IngredientNutrition],
    rules: ArchiveRules,
) -> int | None:
    """Energy over the meal type's reference, rounded and clamped, or ``None`` if unweighable."""
    total = Decimal(0)
    for line in lines:
        kcal = line_kcal(line, table)
        if kcal is None:
            return None
        total += kcal
    estimate = int((total / rules.reference_kcal[meal_type]).to_integral_value(ROUND_HALF_EVEN))
    return max(rules.servings.min, min(rules.servings.max, estimate))


# --- Import -----------------------------------------------------------------------------------


@dataclass
class ImportReport:
    """What the import read, kept and dropped, for the data card."""

    read: int = 0
    estimated: int = 0
    dropped: Counter[str] = field(default_factory=Counter)
    kept_by_collection: Counter[str] = field(default_factory=Counter)
    kept_by_meal_type: Counter[str] = field(default_factory=Counter)
    unknown: Counter[str] = field(default_factory=Counter)
    without_quantity: Counter[str] = field(default_factory=Counter)
    from_method: int = 0
    recipes_with_method_amounts: int = 0
    needs: dict[str, set[str]] = field(default_factory=dict)

    def render_needs(self) -> str:
        """Each ingredient that recipes passing rules 1 to 3 use, with its units, as JSON."""
        payload = {kg_id: sorted(units) for kg_id, units in sorted(self.needs.items())}
        return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"

    def render(self, rules: ArchiveRules) -> str:
        """The report as stable, indented JSON."""
        payload = {
            "source": rules.source.model_dump(),
            "read": self.read,
            "kept": sum(self.kept_by_collection.values()),
            "dropped": dict(sorted(self.dropped.items())),
            "kept_by_collection": dict(sorted(self.kept_by_collection.items())),
            "kept_by_meal_type": dict(sorted(self.kept_by_meal_type.items())),
            "servings_estimated": self.estimated,
            "amounts_from_method": self.from_method,
            "kept_recipes_with_amounts_from_method": self.recipes_with_method_amounts,
            "top_unknown_names": _top(self.unknown),
            "top_lines_without_quantity": _top(self.without_quantity),
        }
        return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def _top(counts: Counter[str]) -> list[tuple[str, int]]:
    return [(name, count) for name, count in sorted(counts.items(), key=lambda i: (-i[1], i[0]))][
        :_TOP
    ]


def import_records(
    records: Iterable[Mapping[str, object]],
    rules: ArchiveRules,
    kg: KnowledgeGraph,
    table: Mapping[str, IngredientNutrition],
) -> tuple[tuple[Recipe, ...], ImportReport]:
    """Apply the rules to archive records; the kept recipes sorted by id, and the report."""
    countable = frozenset(kg_id for kg_id, row in table.items() if "piece" in row.unit_weights)
    parser = LineParser(rules, kg, countable)
    foods = main_foods(rules, kg)
    report = ImportReport()
    kept: dict[str, Recipe] = {}
    for record in records:
        report.read += 1
        outcome = _import_one(record, rules, parser, table, report, MainFoods(kg, foods))
        if isinstance(outcome, str):
            report.dropped[outcome] += 1
            continue
        kept[outcome.id] = outcome
        report.kept_by_collection[str(record.get("collection"))] += 1
        report.kept_by_meal_type[next(iter(outcome.meal_types))] += 1
        if outcome.provenance is not None and outcome.provenance.servings_estimated:
            report.estimated += 1
    return tuple(kept[key] for key in sorted(kept)), report


@dataclass(frozen=True, slots=True)
class MainFoods:
    """The graph and the main-food title words it resolves, for the title check."""

    kg: KnowledgeGraph
    words: Mapping[str, str]


def _import_one(
    record: Mapping[str, object],
    rules: ArchiveRules,
    parser: LineParser,
    table: Mapping[str, IngredientNutrition],
    report: ImportReport,
    foods: "MainFoods",
) -> Recipe | DropReason:
    body = str(record.get("body", ""))
    section = body.split("## Directions")[0]
    raw_lines = [line for line in section.splitlines() if line.strip().startswith("- ")]
    if not raw_lines:
        return "no ingredient list"
    method = body.split("## Directions", 1)[1] if "## Directions" in body else ""
    lines: list[ParsedLine] = []
    problems: list[LineProblem] = []
    from_method = 0
    for raw_line in raw_lines:
        parsed = parser.parse(raw_line)
        if (
            isinstance(parsed, LineProblem)
            and rules.quantities_from_method
            and (found := parser.from_method(parsed, raw_line, method)) is not None
        ):
            parsed = (found,)
            from_method += 1
        if isinstance(parsed, LineProblem):
            problems.append(parsed)
        else:
            lines.extend(parsed)
    if any(problem.reason == "quantity" for problem in problems):
        for problem in problems:
            if problem.reason == "quantity":
                report.without_quantity[problem.name] += 1
        return "a line without a quantity"
    if problems:
        for problem in problems:
            report.unknown[problem.name] += 1
        return "an unknown ingredient"
    if not lines:
        return "no ingredient list"
    title = str(record.get("title", ""))
    matched = meal_rule(title, rules)
    if matched is None:
        return "no meal type"
    rule_id, meal_type = matched
    if meal_type is None:
        return "no meal type"
    if unlisted_main_foods(title, (line.kg_id for line in lines), foods.words, rules, foods.kg):
        return "a main food the title names is not listed"
    for line in lines:
        report.needs.setdefault(line.kg_id, set()).add(line.unit)
    if any(line_grams(line, table) is None for line in lines):
        return "an ingredient the nutrient table cannot weigh"
    servings = stated_servings(body)
    estimated = servings is None
    if servings is None:
        servings = estimate_servings(lines, meal_type, table, rules)
    if servings is None:  # pragma: no cover - every line was weighed above
        return "an ingredient the nutrient table cannot weigh"
    planned = [_weighable(line, table) for line in lines]
    try:
        recipe = _recipe(
            record, title, meal_type, servings, estimated, rule_id, planned, rules, from_method
        )
    except (ValidationError, ValueError):
        return "an invalid record"
    report.from_method += from_method
    report.recipes_with_method_amounts += bool(from_method)
    return recipe


def _weighable(line: ParsedLine, table: Mapping[str, IngredientNutrition]) -> ParsedLine:
    """The line in a unit planning can weigh: its own, or grams when only a conversion can.

    Planning weighs a line only by its own unit's weight in the table, so a cup weighed
    through the tablespoon becomes grams. The line as written stays in ``raw``.
    """
    row = table[line.kg_id]
    if line.unit == "g" or line.unit in row.unit_weights:
        return line
    grams = line_grams(line, table)
    if grams is None:  # pragma: no cover - the caller weighed every line
        raise ValueError(f"cannot weigh {line.kg_id}")
    quantity = grams.quantize(_THOUSANDTH, rounding=ROUND_HALF_EVEN)
    return ParsedLine(raw=line.raw, name=line.name, kg_id=line.kg_id, quantity=quantity, unit="g")


def _recipe(
    record: Mapping[str, object],
    title: str,
    meal_type: MealType,
    servings: int,
    estimated: bool,
    rule_id: str,
    lines: Sequence[ParsedLine],
    rules: ArchiveRules,
    from_method: int,
) -> Recipe:
    collection = str(record["collection"])
    slug = str(record["slug"])
    book = str(record["source_title"])
    year = int(str(record["source_year"]))
    source = rules.source
    return Recipe(
        id=recipe_id(collection, slug),
        title=title.strip()[:_TEXT_MAX],
        meal_types=frozenset({meal_type}),
        servings=servings,
        ingredients=tuple(
            IngredientLine(
                raw=line.raw,
                name=line.name,
                quantity=line.quantity,
                unit=line.unit,
                kg_id=line.kg_id,
            )
            for line in lines
        ),
        steps_url=HttpUrl(
            f"{_PAGE_HOST}/{source.repository}/blob/{source.commit}/collections/"
            f"{collection}/recipes/{slug}.md"
        ),
        source=f"{book} ({year}), via open-recipe-archive"[:_TEXT_MAX],
        license=source.license,
        provenance=RecipeProvenance(
            collection=collection,
            book=book[:_TEXT_MAX],
            author=str(record["author"])[:_TEXT_MAX] if record.get("author") else None,
            year=year,
            book_url=HttpUrl(str(record["source_url"])),
            meal_rule=rule_id,
            servings_estimated=estimated,
            amounts_from_method=from_method,
        ),
    )


def recipe_id(collection: str, slug: str) -> str:
    """A readable, unique id: the slug, shortened, and a digest of collection and slug."""
    readable = re.sub(r"[^a-z0-9]+", "-", slug.lower()).strip("-")[:_ID_SLUG].strip("-")
    digest = hashlib.sha256(f"{collection}/{slug}".encode()).hexdigest()[:_ID_HASH]
    return f"{_ID_PREFIX}-{readable}-{digest}" if readable else f"{_ID_PREFIX}-{digest}"


# --- Source files -----------------------------------------------------------------------------


def source_paths(rules: ArchiveRules) -> tuple[str, ...]:
    """Each collection's recipe file, as a path inside the repository."""
    return tuple(f"collections/{slug}/recipes.jsonl" for slug in rules.collections)


def fetch(
    rules: ArchiveRules, cache: Path, settings: ArchiveSettings, client: httpx.Client
) -> dict[str, Path]:
    """Download each source file into the cache, once; their local paths by repository path.

    Raises:
        ConfigError: A file could not be downloaded, or is larger than allowed.
    """
    paths: dict[str, Path] = {}
    limit = settings.max_file_mb * _MB
    for path in source_paths(rules):
        target = cache / rules.source.commit / path
        if not target.is_file():
            url = f"{_RAW_HOST}/{rules.source.repository}/{rules.source.commit}/{path}"
            chunks: list[bytes] = []
            size = 0
            with client.stream("GET", url, timeout=settings.timeout_s) as response:
                if response.status_code != httpx.codes.OK:
                    raise ConfigError(
                        "An archive file could not be downloaded.",
                        errors={path: [f"HTTP {response.status_code}"]},
                    )
                for chunk in response.iter_bytes():
                    size += len(chunk)
                    if size > limit:
                        raise ConfigError(
                            "An archive file is larger than allowed.",
                            errors={path: [f"more than {settings.max_file_mb} MB"]},
                        )
                    chunks.append(chunk)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"".join(chunks))
        paths[path] = target
    return paths


def checksums(paths: Mapping[str, Path]) -> dict[str, str]:
    """SHA-256 of each file, by repository path."""
    return {path: hashlib.sha256(local.read_bytes()).hexdigest() for path, local in paths.items()}


def verify(paths: Mapping[str, Path], manifest: Mapping[str, object]) -> None:
    """Check every file against the committed manifest.

    Raises:
        ConfigError: A file is missing from the manifest or its checksum differs.
    """
    expected = manifest.get("files")
    if not isinstance(expected, dict):
        raise ConfigError("The archive manifest is invalid.", errors={"files": ["missing"]})
    errors = {
        path: ["The checksum differs from the manifest."]
        for path, digest in checksums(paths).items()
        if expected.get(path) != digest
    }
    if errors:
        raise ConfigError("An archive file differs from the manifest.", errors=errors)


def read_records(paths: Mapping[str, Path]) -> Iterator[Mapping[str, object]]:
    """Every record of every file, in file order; each line is parsed as JSON, nothing more."""
    for local in paths.values():
        with local.open(encoding="utf-8") as handle:
            for line in handle:
                if line.strip():
                    record = json.loads(line)
                    if isinstance(record, dict):
                        yield record


def main(argv: Sequence[str] | None = None) -> int:
    """Download, verify and import the archive; write the recipes and the report."""
    parser = argparse.ArgumentParser(prog="nutricart-archive", description=__doc__)
    parser.add_argument(
        "--pin",
        action="store_true",
        help="Write the manifest from the downloaded files instead of checking them.",
    )
    args = parser.parse_args(argv)
    # The import is a build step: it needs no keys, so it reads the offline profile.
    settings = load_settings(mode="offline")
    data = settings.root / "data"
    rules = load_rules(data / RULES_FILE)
    with httpx.Client(follow_redirects=False) as client:
        paths = fetch(rules, data / CACHE_DIR, settings.archive, client)
    manifest_path = data / MANIFEST_FILE
    if args.pin:
        manifest = {
            "repository": rules.source.repository,
            "commit": rules.source.commit,
            "files": checksums(paths),
        }
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    verify(paths, json.loads(manifest_path.read_text(encoding="utf-8")))
    kg = load_knowledge_graph(data / "kg")
    table = load_nutrition_table(data / NUTRITION_FILE)
    recipes, report = import_records(read_records(paths), rules, kg, table)
    (data / RECIPES_FILE).write_text(render_recipes(recipes), encoding="utf-8")
    (data / REPORT_FILE).write_text(report.render(rules), encoding="utf-8")
    (data / NEEDS_FILE).write_text(report.render_needs(), encoding="utf-8")
    sys.stdout.write(f"Read {report.read} recipes, kept {len(recipes)}.\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
