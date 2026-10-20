<!--
SPDX-FileCopyrightText: 2026 Longho Bernard
SPDX-License-Identifier: CC-BY-4.0
-->

# ADR-040: Knowledge graph v2

- Status: Accepted
- Date: 2026-10-20
- Refines: ADR-023 (the archive evaluation library), ADR-039 (how it is imported)

## Context and problem statement

Build step 10 grows the knowledge graph from about 230 ingredients to about 400. The first
archive import showed where the gaps are: unknown names dropped 3,135 recipes, led by
molasses, cloves, currants, brandy, allspice, suet and mace. The graph decides safety, so
every node added is a claim about allergens and diets. That raises three questions: which
nodes to add, how to model ingredients whose make-up varies, and how to keep the benchmark
honest.

## Decision outcome

- **240 new ingredients, 472 in all.** That is more than the plan's "about 400". Most of the
  extra nodes have no relation, such as vegetables and spices, and each one keeps an archive
  recipe from dropping. 164 of the new nodes are related to another node: 30 reach milk, 26
  wheat, 18 fish, 10 soy, 8 egg, 8 tree nut, 4 sesame, 3 shellfish and 2 peanut.
- **Where they come from.** Two sources, both in the same hand-curated YAML with the same
  citation rule:
  - the archive's most frequent unknown names;
  - prepared foods known to hide an allergen. Kimchi carries fish sauce and shrimp paste,
    Thai curry paste carries shrimp paste, tapenade carries anchovy, mole carries sesame,
    almond and peanut, barbecue sauce carries Worcestershire sauce, and refried beans carry
    lard.
- **Modelling rules for ambiguous foods,** stated in the YAML header. Each fails closed:
  - milk includes goat and sheep milk, as FDA guidance does since 2025;
  - chestnut is a tree nut although the FDA's 2025 list does not name it;
  - chocolate and margarine contain milk;
  - bare "stock" or "broth" is meat and poultry stock;
  - bare "noodles" are egg noodles;
  - dripping is fat from any roast meat;
  - cochineal (carmine) breaks vegetarian diets, citing 21 CFR 73.100.
- **Historical synonyms grow to 23:** "fowl", "eschalot", and old spellings such as "tumeric"
  and "sal aratus". A new `spelling` citation covers the spellings. They still resolve only
  for the import.
- **The archive's name parser also fails closed on adjectives.** A dropped word that is an
  ingredient with "-ed" added counts as an ingredient. So "buttered toast" stays unknown
  rather than becoming bread, which would hide the milk. "Anchovy butter" is now a node of its
  own, made from anchovy and butter.
- **No embedding fallback for resolution.** The implementation plan's §5.2 allows a
  nearest-neighbour match above a threshold when no name matches. It is left out: a near
  neighbour of "anchovy butter" is butter, so the fallback can open a safety hole that no
  threshold reliably closes. Unknown names stay unknown and fail closed.
- **The benchmark is not tuned to.** The new nodes come from the archive and from culinary
  references, never from the benchmark's test split. Kiwi was dropped from v2 because note
  dev-010 is the benchmark's "unknown allergy" case, and a known kiwi would erase that case.
  Two dev gold profiles and one dev conversation change "olives" to the graph's name,
  "olive"; no gold answer changes.

### The import after v2

Recipes whose every ingredient line has an amount and every name is known (rules 1 and 2)
nearly doubled, from 1,430 to 2,821. Recipes kept moved only from 48 to 49, because most of
the newly readable recipes fail later rules:

| Rule | v1 | v2 |
|---|---|---|
| 1. A line without a quantity | 14,926 | 14,949 |
| 2. An unknown ingredient | 3,135 | 1,721 |
| 3. No meal type | 906 | 1,812 |
| 4. No yield, and the energy cannot be computed | 476 | 960 |

Rule 1 grew by 23 because some recipes that used to fail on an unknown name now resolve, and
then fail on a line without an amount.

### Consequences

- Good: the graph now names many hidden-allergen carriers a dietitian would expect it to know.
  Every new relation is cited, and every ambiguous food fails closed.
- Bad: v2 rejects more recipes than a looser reading would. For example, chocolate now counts
  as milk, so it breaks vegan diets.
- Bad: most newly readable archive recipes still drop under rule 4. The nutrient table weighs
  only the project library's ingredients, and rebuilding it is the linker v2 work.
- Open: "vegetable oil" in a U.S. recipe is usually soybean oil. The graph's own rule says
  refined oils keep their source allergen, but v1 relates vegetable oil to nothing. Fixing
  that removes recipes from soy-free plans, so it is left for the author to decide.

### Revisit when

The nutrient table is rebuilt for archive ingredients, the benchmark's hidden-allergen test
split is scored, or a reviewer disputes a modelling rule.
