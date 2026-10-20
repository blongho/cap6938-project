<!--
SPDX-FileCopyrightText: 2026 Longho Bernard
SPDX-License-Identifier: CC-BY-4.0
-->

# ADR-039: How the archive library is imported

- Status: Accepted
- Date: 2026-10-20
- Refines: ADR-023 (the archive evaluation library)

## Context and problem statement

ADR-023 set four rules for importing open-recipe-archive and left the details open: which
collections count as English, how old measures convert, where historical synonyms live, how
a yield is estimated, and how the import runs. The first import also showed how hard rule 1
bites.

## Decision outcome

- **English collections** are the 12 whose every source book is written in English (19,491
  recipes). The bilingual Finnish–English book is left out. *La Cuisine Creole* (1885) is
  written in English despite its title.
- **Everything the rule decides is data** in `data/recipes/archive/rules.yaml`: the pinned
  commit, the collections, the measures, the words of size and description, the lines that
  may go without a quantity, the meal-type rules and the reference energies.
- **Measures** convert into the closed unit set by fixed factors: a quart is 946 ml, a pint
  473 ml, a gill 118 ml, a wine glass 60 ml, a pound 453.6 g, an ounce 28.35 g, a dessert
  spoon 2 tsp, a salt spoon ¼ tsp, a dozen 12 pieces. A teacup is taken as ¾ cup; old
  teacups varied, so this is an approximation. "Clove" is a measure only for garlic.
- **Historical synonyms live in `data/kg/synonyms.yaml`,** each with a citation, and resolve
  only with `resolve(..., historical=True)`, which only the importer asks for. Some are modern
  words with another meaning: "soda" in a client's note is a soft drink, not baking soda.
  A synonym never adds an ingredient or a relation.
- **Names fail closed.** When a whole name does not resolve, a shorter tail may ("pippin
  apples" is apple), but only if none of the words dropped is an ingredient itself: "anchovy
  butter" is not read as butter, which would hide the fish.
- **Without a quantity,** water is left out and salt or pepper becomes a pinch; any other line
  without one drops the recipe (rule 1).
- **Meal types** come from the first title rule that matches: sauces, preserves and drinks
  first (dropped), then breakfast, lunch, dinner and snack words. Puddings, pies and side
  dishes match no rule and are dropped. Each kept recipe records its rule and word.
- **Yields.** A yield the text states ("for six persons") is used. Otherwise the recipe's
  energy, from the committed nutrient table, is divided by its meal type's reference energy
  (500, 600, 700 or 200 kcal: the 2,000-calorie Daily Value day split by the planner's
  default meal shares), rounded and clamped to 1–12. When the table cannot weigh a line, the
  recipe drops under rule 4.
- **The import runs as `nox -s archive`.** It downloads each collection's file once into the
  gitignored cache, refuses one larger than `archive.max_file_mb`, checks it against
  `manifest.json` (written once with `--pin`), and treats it as JSON lines only. It writes
  `recipes.jsonl` and `report.json`, whose drop counts feed the data card. The recipes keep
  the Unlicense, which joins the allowlist and has its own REUSE annotation.
- **Recipes carry provenance** in a new optional `Recipe.provenance` field; the project
  library's file is unchanged.

### The first import

19,491 recipes read, 48 kept. Rule 1 dropped 14,926: most old ingredient lists name an
ingredient without its amount, which the method gives ("Mix three table-spoonfuls of flour
with a quart of milk"). Rule 2 dropped 3,135, rule 3 906 and rule 4 476.

**Open decision: reading quantities from the method.** A probe that looked for each missing
amount in the directions, with the same parser, raised the recipes passing rules 1 and 2
from 1,563 to 3,301. It would change rule 1 as ADR-023 states it, so it waits for the
author's decision, and for a check of how often the amount it finds is the right one.

### Consequences

- Good: every kept recipe traces to its book, its rule and its estimate, and the import is
  repeatable byte for byte from the pinned commit.
- Bad: 48 recipes cannot support most notes. Knowledge graph v2 (rule 2), a nutrient table
  covering archive ingredients (rule 4) and the open decision above (rule 1) all add recipes;
  none of them is a hand pick.
- Bad: the archive is not plannable yet: it has no vectors and no relevance judgments.

### Revisit when

The open decision is taken, knowledge graph v2 lands, or the nutrient table is rebuilt; each
means re-running `nox -s archive` and updating the data card, all before the rule is frozen.
