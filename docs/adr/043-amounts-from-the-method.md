<!--
SPDX-FileCopyrightText: 2026 Longho Bernard
SPDX-License-Identifier: CC-BY-4.0
-->

# ADR-043: Archive amounts read from the method

- Status: Accepted
- Date: 2026-10-20
- Refines: ADR-023 (rule 1) and ADR-039 (its open decision)

## Context and problem statement

Rule 1 of the archive import drops a recipe when an ingredient line has no amount. Old books
often list "flour" and give the amount in the method ("mix three table-spoonfuls of flour with
a quart of milk"). Rule 1 dropped 14,949 of 19,491 recipes. ADR-039 left open whether to read
those amounts from the method; the author decided yes, provided the rule is checked for
accuracy on a sample.

## Decision outcome

**A line without an amount takes it from the method, under a strict rule** (`rules.yaml`:
`quantities_from_method`, `vague_words`, `relative_words`):

- **Same food on both sides.** The line and the method phrase must each name the ingredient
  with no other word dropped, size words and descriptors aside. "The yolks of two eggs" is not
  two eggs, and "butter for greasing" is skipped, because it names a use.
- **The longest phrase.** The amount is the longest phrase that ends with the name and starts
  with an explicit amount, read clause by clause: "half a dozen cloves", "three and one half
  cups flour".
- **Refused when the amount is:**
  - a part of the food ("the juice of half a lemon");
  - a ratio anywhere in its sentence ("to each quart allow a pound", "3/4 pound sugar to 1
    pound citron");
  - vague ("a little sugar", "a layer of sugar");
  - a measure left out ("2 of wine");
  - a bare count of a food the nutrient table cannot weigh by the piece ("a good beef stock").
- **Recorded on the recipe.** Each line marks its amount as "from the method", and
  `Recipe.provenance.amounts_from_method` counts those lines.

### Accuracy, checked by hand

Each sample was 30 lines drawn at random from all lines given an amount this way. I judged
each against its method. The rule was tightened after each development sample, and the last
sample was drawn once, on a new seed, after tuning stopped.

| Sample | Rule | Correct |
|---|---|---|
| Development 1 | first version: shortest phrase, no strictness | 13 / 30 |
| Development 2 | same food on both sides, vague words, longest phrase | 24 / 30 |
| Development 3 | ratios across a sentence, bare counts only for countable foods | 24 / 30 |
| Development 4 | parts of a food, mixed numbers | 29 / 30 |
| **Held out** | the rule as committed, before the use rule below | **28 / 30** |

The two held-out errors were the same food used twice: "butter for greasing" took the cake's
butter, and "cold milk" took the filling's milk. A last rule skips lines that name a use. It
can only remove amounts, so it cannot lower the held-out figure. It cannot catch "cold milk".

### The yield

2,269 lines across the archive take an amount from the method. Recipes passing rules 1 and 2
grew only from 2,821 to 2,863, because a recipe passes only when every missing amount is
found. The archive keeps 50 recipes, one of them using an amount from the method; most of the
newly passing recipes have no meal-type rule or cannot be weighed by the nutrient table. The
loose first version's larger gain (3,614 recipes passing rules 1 and 2) came at 43% accuracy,
so it was not kept.

### Consequences

- Good: the rule stays mechanical and published, with its accuracy measured on a held-out
  sample.
- Bad: it adds few recipes for now. Its value grows once the nutrient table covers archive
  ingredients (rule 4).
- Bad: an ingredient used twice for different purposes can still take the wrong amount, about
  1 line in 15 on the held-out sample.

### Revisit when

The nutrient table is rebuilt for archive ingredients, or a later sample shows lower accuracy.
