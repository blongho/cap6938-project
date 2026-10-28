# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""A keyword safety checker, for ablation A2 only: what the knowledge graph is measured against.

It forbids the same root foods as the knowledge-graph checker (milk for a milk allergy, meat
and poultry for a pescatarian diet) but never closes over the graph: a line is unsafe only
when its words name a root, so butter passes a milk allergy and chicken passes a vegetarian
diet. An ingredient it does not recognise passes too. It does not fail closed, which is why
the demo and the API refuse it and an evaluation run still scores with the graph.
"""

from nutricart.domain.models import (
    ClientProfile,
    ForbiddenEntry,
    ForbiddenSet,
    Recipe,
    Violation,
)
from nutricart.kg.loader import NodeKind, normalize_name
from nutricart.kg.reasoner import KnowledgeGraphChecker, mentions


class KeywordChecker(KnowledgeGraphChecker):
    """Implements the ``Checker`` port by matching the root foods' labels as words."""

    def members(self, kg_id: str) -> frozenset[str]:
        """Only ``kg_id`` itself: a keyword knows nothing made from it."""
        return frozenset({kg_id})

    def compile_constraints(self, profile: ClientProfile) -> ForbiddenSet:
        """The profile's root foods, each with the reason that names it, and nothing below."""
        entries: dict[str, ForbiddenEntry] = {}
        for cause in self.causes(profile):
            label = self._kg.label(NodeKind.INGREDIENT, cause.root)
            entries.setdefault(
                cause.root,
                ForbiddenEntry(kg_id=cause.root, rule=cause.rule, kg_path=(label, *cause.tail)),
            )
        unresolved = frozenset(
            exclusion for exclusion in profile.exclusions if self._kg.resolve(exclusion) is None
        )
        return ForbiddenSet(entries=entries, unresolved_exclusions=unresolved)

    def check(self, recipe: Recipe, forbidden: ForbiddenSet) -> tuple[Violation, ...]:
        """Every line whose name or text names a forbidden root or an unresolved exclusion."""
        words = {kg_id: self._kg.label(NodeKind.INGREDIENT, kg_id) for kg_id in forbidden.entries}
        violations: list[Violation] = []
        for line in recipe.ingredients:
            text = f"{normalize_name(line.name)} {normalize_name(line.raw)}"
            for kg_id, entry in forbidden.entries.items():
                if mentions(text, words[kg_id]):
                    violations.append(
                        Violation(
                            recipe_id=recipe.id,
                            ingredient=line.name,
                            rule=entry.rule,
                            kg_path=(line.name, *entry.kg_path),
                        )
                    )
            for exclusion in sorted(forbidden.unresolved_exclusions):
                if mentions(text, exclusion):
                    violations.append(
                        Violation(
                            recipe_id=recipe.id,
                            ingredient=line.name,
                            rule="exclusion",
                            kg_path=(line.name, f"Exclusion: {exclusion}"),
                        )
                    )
        return tuple(violations)
