# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Assemble and validate the knowledge graph from ``data/kg/*.yaml``.

Validation happens here, at load, so a malformed graph stops startup instead of quietly
weakening a safety check. Every relation must point at a node that exists. Each name must
resolve to exactly one ingredient, each diet word to one diet, and an ambiguous allergy word
must not also name an ingredient. The ``is_a``/``derived_from`` relations and diet inclusion
must be acyclic, so their closures are well defined.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Final

import networkx as nx
from pydantic import BaseModel, ValidationError

from nutricart.domain.errors import ConfigError, validation_messages
from nutricart.domain.kg_schema import (
    AllergenCatalog,
    DietCatalog,
    IngredientCatalog,
    SynonymCatalog,
)
from nutricart.yamlio import read_mapping

ALLERGENS_FILE: Final = "allergens.yaml"
DIETS_FILE: Final = "diets.yaml"
INGREDIENTS_FILE: Final = "ingredients.yaml"
SYNONYMS_FILE: Final = "synonyms.yaml"
_INVALID: Final = "The knowledge graph is invalid. Each entry in errors names a file and node."
_WHITESPACE: Final = re.compile(r"\s+")


class Relation(StrEnum):
    """Edge labels, shared by the reasoner and the Turtle export."""

    IS_A = "isA"
    DERIVED_FROM = "derivedFrom"
    CONTAINS_ALLERGEN = "containsAllergen"
    VIOLATES_DIET = "violatesDiet"
    INCLUDES = "includes"


class NodeKind(StrEnum):
    """Node namespaces. An ingredient and an allergen class may share an id, such as milk."""

    INGREDIENT = "ingredient"
    ALLERGEN = "allergen"
    DIET = "diet"


def node_key(kind: NodeKind, kg_id: str) -> str:
    """The graph key of a node, unique across namespaces."""
    return f"{kind.value}:{kg_id}"


def normalize_name(text: str) -> str:
    """Canonical form for name lookup: case-folded, single-spaced, underscores as spaces."""
    return _WHITESPACE.sub(" ", text.replace("_", " ")).strip().casefold()


def term_key(text: str) -> str:
    """Lookup form for diet and allergy words, where "plant-based" equals "plant based"."""
    return normalize_name(text.replace("-", " "))


def singular_forms(name: str) -> tuple[str, ...]:
    """Plural-to-singular guesses, tried only after an exact lookup fails."""
    forms: list[str] = []
    if name.endswith("ies") and len(name) > 4:
        forms.append(f"{name[:-3]}y")
    if name.endswith("oes") and len(name) > 4:
        forms.append(name[:-2])
    if name.endswith("es") and len(name) > 3:
        forms.append(name[:-2])
    if name.endswith("s") and not name.endswith("ss") and len(name) > 3:
        forms.append(name[:-1])
    return tuple(forms)


@dataclass(frozen=True, slots=True)
class KnowledgeGraph:
    """The validated graph plus the indexes the reasoner queries.

    Attributes:
        graph: Every node and typed edge; the source of the Turtle export.
        composition: ``is_a`` and ``derived_from`` edges only, pointing child to parent.
        diet_includes: Diet inclusion edges, pointing a diet to the diets it includes.
        labels: Display label of every node key.
        names: Normalized id, label, alias or buy-as name to ingredient id.
        aliases: Declared aliases per ingredient id, for export.
        buy_as: The form to buy, per ingredient that declares one.
        historical: Normalized historical cookbook name to ingredient id, used only when
            resolving with ``historical=True``.
        allergen_roots: Allergen id to the ingredient ids that contain it directly.
        diet_roots: Diet id to the ingredient ids that break it directly.
        references: Citation keys to citations.
        diet_terms: Diet word (id, label or alias, as :func:`term_key`) to diet id.
        ambiguous_terms: Ambiguous allergy word to every allergen id it can mean.
    """

    graph: nx.MultiDiGraph[str]
    composition: nx.DiGraph[str]
    diet_includes: nx.DiGraph[str]
    labels: Mapping[str, str]
    names: Mapping[str, str]
    aliases: Mapping[str, tuple[str, ...]]
    buy_as: Mapping[str, str]
    historical: Mapping[str, str]
    allergen_roots: Mapping[str, tuple[str, ...]]
    diet_roots: Mapping[str, tuple[str, ...]]
    references: Mapping[str, str]
    diet_terms: Mapping[str, str]
    ambiguous_terms: Mapping[str, tuple[str, ...]]

    @property
    def ingredient_ids(self) -> frozenset[str]:
        """Every ingredient id in the graph."""
        return frozenset(self.aliases)

    def label(self, kind: NodeKind, kg_id: str) -> str:
        """Display label of a node."""
        return self.labels[node_key(kind, kg_id)]

    def buy_name(self, kg_id: str) -> str:
        """What a shopper looks for: the ingredient's buy-as name, else its label."""
        return self.buy_as.get(kg_id) or self.label(NodeKind.INGREDIENT, kg_id)

    def diets_in_force(self, diet: str) -> tuple[str, ...]:
        """The diet itself, then every diet it includes, nearest first."""
        reachable = nx.single_source_shortest_path_length(self.diet_includes, diet)
        return tuple(sorted(reachable, key=lambda item: (reachable[item], item)))

    def kinds(self, kg_id: str) -> tuple[str, ...]:
        """The ingredients ``kg_id`` is a kind of, through direct ``is_a`` edges."""
        key = node_key(NodeKind.INGREDIENT, kg_id)
        return tuple(
            sorted(
                target.split(":", 1)[1]
                for _, target, relation in self.graph.out_edges(key, keys=True)
                if relation == Relation.IS_A.value
            )
        )

    def siblings(self, kg_id: str) -> tuple[str, ...]:
        """Other ingredients of the same kind: every direct ``is_a`` child of its parents."""
        found: set[str] = set()
        for parent in self.kinds(kg_id):
            key = node_key(NodeKind.INGREDIENT, parent)
            found.update(
                source.split(":", 1)[1]
                for source, _, relation in self.graph.in_edges(key, keys=True)
                if relation == Relation.IS_A.value
            )
        return tuple(sorted(found - {kg_id}))

    def resolve(self, name: str, *, historical: bool = False) -> str | None:
        """Map an ingredient name to its id.

        Exact names and aliases are tried first, then singular forms, then plural forms, so
        "anchovies" finds anchovy and "pea" finds peas. With ``historical``, old cookbook
        names such as "saleratus" also resolve; only the archive import asks for them.
        """
        normalized = normalize_name(name)
        candidates = (normalized, *singular_forms(normalized), f"{normalized}s", f"{normalized}es")
        for candidate in candidates:
            if (kg_id := self.names.get(candidate)) is not None:
                return kg_id
        if historical:
            for candidate in candidates:
                if (kg_id := self.historical.get(candidate)) is not None:
                    return kg_id
        return None


def _validated[ModelT: BaseModel](model: type[ModelT], path: Path) -> ModelT:
    raw = read_mapping(path, shown=path.name, message=_INVALID)
    try:
        return model.model_validate(raw)
    except ValidationError as exc:
        raise ConfigError(
            _INVALID, errors=validation_messages(exc, prefix=f"{path.name}: ", whole="file")
        ) from None


def _cycle_message(graph: nx.DiGraph[str], labels: Mapping[str, str]) -> str:
    cycle = nx.find_cycle(graph)
    names = [labels.get(source, source) for source, _ in cycle]
    return " -> ".join([*names, names[0]])


def load_knowledge_graph(kg_dir: Path) -> KnowledgeGraph:
    """Load, cross-check and index the KG files: three required, the synonyms optional.

    Raises:
        ConfigError: A file is missing or malformed, a relation points nowhere, a name is
            ambiguous, or a relation forms a cycle. Errors name files and nodes only.
    """
    allergen_catalog = _validated(AllergenCatalog, kg_dir / ALLERGENS_FILE)
    allergens = allergen_catalog.allergens
    diets = _validated(DietCatalog, kg_dir / DIETS_FILE).diets
    catalog = _validated(IngredientCatalog, kg_dir / INGREDIENTS_FILE)
    # Historical synonyms are optional: a graph without them simply resolves no old names.
    synonyms = (
        _validated(SynonymCatalog, kg_dir / SYNONYMS_FILE).synonyms
        if (kg_dir / SYNONYMS_FILE).is_file()
        else ()
    )

    errors: dict[str, list[str]] = {}

    def problem(file: str, node: str, message: str) -> None:
        errors.setdefault(f"{file}: {node}", []).append(message)

    allergen_ids = {item.id for item in allergens}
    diet_ids = {item.id for item in diets}
    ingredient_ids = {item.id for item in catalog.ingredients}

    graph: nx.MultiDiGraph[str] = nx.MultiDiGraph()
    labels: dict[str, str] = {}
    for allergen in allergens:
        key = node_key(NodeKind.ALLERGEN, allergen.id)
        labels[key] = allergen.label
        graph.add_node(key, kind=NodeKind.ALLERGEN.value)
    for diet in diets:
        key = node_key(NodeKind.DIET, diet.id)
        labels[key] = diet.label
        graph.add_node(key, kind=NodeKind.DIET.value)
    for ingredient in catalog.ingredients:
        key = node_key(NodeKind.INGREDIENT, ingredient.id)
        labels[key] = ingredient.label
        graph.add_node(key, kind=NodeKind.INGREDIENT.value)

    diet_includes: nx.DiGraph[str] = nx.DiGraph()
    diet_includes.add_nodes_from(diet_ids)
    for diet in diets:
        for included in diet.includes:
            if included not in diet_ids or included == diet.id:
                problem(DIETS_FILE, diet.id, f"includes an unknown or self diet: {included}")
                continue
            diet_includes.add_edge(diet.id, included)
            graph.add_edge(
                node_key(NodeKind.DIET, diet.id),
                node_key(NodeKind.DIET, included),
                key=Relation.INCLUDES.value,
            )

    composition: nx.DiGraph[str] = nx.DiGraph()
    composition.add_nodes_from(ingredient_ids)
    allergen_roots: dict[str, list[str]] = {item: [] for item in allergen_ids}
    diet_roots: dict[str, list[str]] = {item: [] for item in diet_ids}
    names: dict[str, str] = {}
    aliases: dict[str, tuple[str, ...]] = {}
    buy_as: dict[str, str] = {}

    for ingredient in catalog.ingredients:
        source = node_key(NodeKind.INGREDIENT, ingredient.id)
        relations: Iterable[tuple[Relation, tuple[str, ...], set[str], NodeKind]] = (
            (Relation.IS_A, ingredient.is_a, ingredient_ids, NodeKind.INGREDIENT),
            (Relation.DERIVED_FROM, ingredient.derived_from, ingredient_ids, NodeKind.INGREDIENT),
            (
                Relation.CONTAINS_ALLERGEN,
                ingredient.contains_allergen,
                allergen_ids,
                NodeKind.ALLERGEN,
            ),
            (Relation.VIOLATES_DIET, ingredient.violates_diet, diet_ids, NodeKind.DIET),
        )
        for relation, targets, known, kind in relations:
            for target in targets:
                if target not in known:
                    problem(
                        INGREDIENTS_FILE,
                        ingredient.id,
                        f"{relation.value} unknown {kind}: {target}",
                    )
                    continue
                graph.add_edge(source, node_key(kind, target), key=relation.value)
                if kind is NodeKind.INGREDIENT:
                    composition.add_edge(ingredient.id, target)
                elif kind is NodeKind.ALLERGEN:
                    allergen_roots[target].append(ingredient.id)
                else:
                    diet_roots[target].append(ingredient.id)

        aliases[ingredient.id] = ingredient.aliases
        own = (ingredient.id, ingredient.label, *ingredient.aliases)
        if ingredient.buy_as is not None:
            buy_as[ingredient.id] = ingredient.buy_as
            own = (*own, ingredient.buy_as)
        for name in {normalize_name(n) for n in own}:
            owner = names.setdefault(name, ingredient.id)
            if owner != ingredient.id:
                problem(
                    INGREDIENTS_FILE, ingredient.id, f"the name '{name}' is also used by {owner}"
                )

    historical: dict[str, str] = {}
    for synonym in synonyms:
        term = normalize_name(synonym.term)
        if synonym.means not in aliases:
            problem(SYNONYMS_FILE, synonym.term, f"means unknown ingredient: {synonym.means}")
        elif term in names:
            problem(SYNONYMS_FILE, synonym.term, f"is already a name of {names[term]}")
        else:
            historical[term] = synonym.means

    diet_terms: dict[str, str] = {}
    for diet in diets:
        for word in {term_key(n) for n in (diet.id, diet.label, *diet.aliases)}:
            owner = diet_terms.setdefault(word, diet.id)
            if owner != diet.id:
                problem(DIETS_FILE, diet.id, f"the word '{word}' is also used by {owner}")
    ambiguous_terms: dict[str, tuple[str, ...]] = {}
    for entry in allergen_catalog.ambiguous_terms:
        for word in {term_key(n) for n in (entry.term, *entry.aliases)}:
            if word in names:
                problem(ALLERGENS_FILE, entry.term, f"'{word}' is also an ingredient name")
            if word in ambiguous_terms:
                problem(ALLERGENS_FILE, entry.term, f"'{word}' is listed twice")
            ambiguous_terms[word] = entry.means

    ingredient_labels = {
        kg_id: labels[node_key(NodeKind.INGREDIENT, kg_id)] for kg_id in ingredient_ids
    }
    if not nx.is_directed_acyclic_graph(composition):
        problem(
            INGREDIENTS_FILE,
            "is_a/derived_from",
            f"cycle: {_cycle_message(composition, ingredient_labels)}",
        )
    if not nx.is_directed_acyclic_graph(diet_includes):
        problem(DIETS_FILE, "includes", f"cycle: {_cycle_message(diet_includes, {})}")
    if errors:
        raise ConfigError(_INVALID, errors=errors)

    return KnowledgeGraph(
        graph=graph,
        composition=composition,
        diet_includes=diet_includes,
        labels=labels,
        names=names,
        aliases=aliases,
        buy_as=buy_as,
        historical=historical,
        allergen_roots={key: tuple(value) for key, value in allergen_roots.items()},
        diet_roots={key: tuple(value) for key, value in diet_roots.items()},
        references=dict(catalog.references),
        diet_terms=diet_terms,
        ambiguous_terms=ambiguous_terms,
    )
