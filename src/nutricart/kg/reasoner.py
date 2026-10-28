# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The symbolic safety gate: compile a profile into forbidden nodes, then check recipes.

A node is forbidden when it reaches a cause through ``is_a``/``derived_from`` edges. A
cause is an ingredient that contains one of the profile's allergens, breaks one of the
diets in force, or is excluded by name. Every forbidden node keeps the path that made it
forbidden, so a rejection reads ``Hummus -> Tahini -> Sesame seed -> Allergen: Sesame``.

The checker fails closed:

* An ingredient the graph cannot resolve is itself a violation.
* A line's ``kg_id`` and its name are both checked, so a wrong id cannot hide an allergen.
* An exclusion the graph cannot name is enforced by word match.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Final

import networkx as nx

from nutricart.domain.models import (
    ClientProfile,
    ForbiddenEntry,
    ForbiddenRule,
    ForbiddenSet,
    IngredientLine,
    Recipe,
    Violation,
    ViolationRule,
)
from nutricart.kg.loader import KnowledgeGraph, NodeKind, normalize_name, singular_forms

UNKNOWN_INGREDIENT_STEP: Final = "Not in the knowledge graph"
# When two causes forbid the same node, the more safety-critical reason is the one shown.
_RULE_PRIORITY: Final[dict[ForbiddenRule, int]] = {"allergen": 0, "diet": 1, "exclusion": 2}


@dataclass(frozen=True, slots=True)
class Cause:
    """One root food a profile forbids, why, and the reason's labels after the root."""

    root: str
    rule: ForbiddenRule
    tail: tuple[str, ...]


class KnowledgeGraphChecker:
    """Implements the ``Checker`` port over a loaded :class:`KnowledgeGraph`."""

    def __init__(self, kg: KnowledgeGraph) -> None:
        """Index the graph for closure queries; parent-to-child edges let BFS run downward."""
        self._kg = kg
        self._children: nx.DiGraph[str] = kg.composition.reverse(copy=True)

    def diets_in_force(self, diet: str) -> tuple[str, ...]:
        """The diet itself, then every diet it includes, nearest first."""
        return self._kg.diets_in_force(diet)

    def members(self, kg_id: str) -> frozenset[str]:
        """Every ingredient that is, or is made from, ``kg_id``, itself included."""
        return frozenset(member for member, _ in self._members(kg_id))

    def compile_constraints(self, profile: ClientProfile) -> ForbiddenSet:
        """Close the profile's allergens, diet and exclusions over the knowledge graph."""
        entries: dict[str, ForbiddenEntry] = {}
        for cause in self.causes(profile):
            for member, path in self._members(cause.root):
                candidate = ForbiddenEntry(
                    kg_id=member, rule=cause.rule, kg_path=(*path, *cause.tail)
                )
                current = entries.get(member)
                if current is None or _rank(candidate) < _rank(current):
                    entries[member] = candidate
        unresolved = frozenset(
            exclusion for exclusion in profile.exclusions if self._kg.resolve(exclusion) is None
        )
        return ForbiddenSet(entries=entries, unresolved_exclusions=unresolved)

    def check(self, recipe: Recipe, forbidden: ForbiddenSet) -> tuple[Violation, ...]:
        """Return every violation in ``recipe``, in ingredient order, without duplicates."""
        violations: dict[tuple[str, str, tuple[str, ...]], Violation] = {}
        for line in recipe.ingredients:
            for rule, path in self._line_violations(line, forbidden):
                violation = Violation(
                    recipe_id=recipe.id, ingredient=line.name, rule=rule, kg_path=path
                )
                violations.setdefault((line.name, rule, path), violation)
        return tuple(violations.values())

    def causes(self, profile: ClientProfile) -> Iterator[Cause]:
        """The root food of each allergen, diet in force and named exclusion in the profile."""
        kg = self._kg
        for allergen in sorted(profile.allergens):
            tail: tuple[str, ...] = (f"Allergen: {kg.label(NodeKind.ALLERGEN, allergen)}",)
            for root in kg.allergen_roots[allergen]:
                yield Cause(root, "allergen", tail)
        chosen = f"Diet: {kg.label(NodeKind.DIET, profile.diet)}"
        for diet in self.diets_in_force(profile.diet):
            label = f"Diet: {kg.label(NodeKind.DIET, diet)}"
            tail = (label,) if diet == profile.diet else (label, chosen)
            for root in kg.diet_roots[diet]:
                yield Cause(root, "diet", tail)
        for exclusion in sorted(profile.exclusions):
            if (excluded := kg.resolve(exclusion)) is not None:
                yield Cause(excluded, "exclusion", (f"Exclusion: {exclusion}",))

    def _members(self, root: str) -> Iterator[tuple[str, tuple[str, ...]]]:
        """Every ingredient that is, or is made from, ``root``, with its path up to ``root``."""
        paths = nx.single_source_shortest_path(self._children, root)
        for member in sorted(paths):
            labels = (self._kg.label(NodeKind.INGREDIENT, node) for node in reversed(paths[member]))
            yield member, tuple(labels)

    def _line_violations(
        self, line: IngredientLine, forbidden: ForbiddenSet
    ) -> Iterator[tuple[ViolationRule, tuple[str, ...]]]:
        candidates: list[str] = []
        unknown = False
        if line.kg_id is not None:
            if line.kg_id in self._kg.ingredient_ids:
                candidates.append(line.kg_id)
            else:
                unknown = True
        resolved = self._kg.resolve(line.name)
        if resolved is not None and resolved not in candidates:
            candidates.append(resolved)
        if unknown or not candidates:
            yield "unknown_ingredient", (line.name, UNKNOWN_INGREDIENT_STEP)
        for kg_id in candidates:
            if (entry := forbidden.entries.get(kg_id)) is not None:
                yield entry.rule, entry.kg_path
        text = f"{normalize_name(line.name)} {normalize_name(line.raw)}"
        for exclusion in sorted(forbidden.unresolved_exclusions):
            if mentions(text, exclusion):
                yield "exclusion", (line.name, f"Exclusion: {exclusion}")


def _rank(entry: ForbiddenEntry) -> tuple[int, int, tuple[str, ...]]:
    return (_RULE_PRIORITY[entry.rule], len(entry.kg_path), entry.kg_path)


def mentions(text: str, term: str) -> bool:
    """Whether ``text`` names ``term``, in singular or plural, as whole words."""
    words = (normalize_name(term), *singular_forms(normalize_name(term)))
    return any(re.search(rf"\b{re.escape(word)}(?:e?s)?\b", text) for word in words)
