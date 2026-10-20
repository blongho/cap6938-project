# Data card: the archive evaluation library

> Edition 3, 2026-10-20, after amounts from the method (ADR-043) and vegetable oil as soy (ADR-044). Counts come from `report.json`, which `nox -s archive` rewrites; this
> card is updated in the same change as a re-import.

The archive library is a second recipe library used only for evaluation (ADR-023, ADR-039).
It is imported by a fixed rule from open-recipe-archive, so the system is also measured on
recipes it did not shape. The demo, the tests and all tuning use the project library.

## Motivation

Results measured only on the project-written library invite the objection that the library
suits the system. The archive's recipes were written by others, a committed rule selects
them, and anyone can rebuild the file from a pinned public commit.

## Composition

| | |
|---|---|
| Source | [open-recipe-archive](https://github.com/AdamBouhmad/open-recipe-archive), commit `ae3bd2c009a8899dfe63b9166fa98ae3fa8041a8` |
| License | Unlicense; the source books are public domain |
| Collections read | 12, every one written in English (listed in `rules.yaml`) |
| Recipes read | 19,491 |
| Recipes kept | 50 |
| By meal type | breakfast 22, lunch 8, dinner 9, snack 11 |
| By collection | canadian-kitchen 15, ye-old-american 13, louisiana-creole 10, victorian-britain 5, australian-table 4, filipino-kitchen 1, indian-kitchen 1, jewish-kitchen 1 |
| Yields estimated | 47 of 50 |
| Lines with an amount from the method | 2,269 in the archive; 1 in a kept recipe |

Each row is a `Recipe` with `license: Unlicense`, a `steps_url` to the recipe at the pinned
commit (the method is read there), and a `provenance` field: collection, book, author, year,
Gutenberg page, the title rule that assigned its meal type, and whether its yield was
estimated.

## Collection and preprocessing

`nox -s archive` downloads each collection's `recipes.jsonl` once into the gitignored
`data/cache/`, checks it against the SHA-256 sums in `manifest.json`, and reads it as JSON
lines only. A recipe is kept only when all four rules of ADR-023 hold:

| Rule | Dropped |
|---|---|
| 1. Every ingredient line yields a quantity, a measure and a name, from the line or, under a strict rule, from the method | 14,874 |
| 2. Every name resolves to a knowledge-graph ingredient, historical synonyms included | 1,754 |
| 3. A title rule assigns a meal type | 1,843 |
| 4. A yield is stated, or the nutrient table can weigh every line to estimate one | 970 |

The rules are applied in that order, so each recipe counts once, under the first rule it
fails. Historical measures become library units (`rules.yaml`): a quart is 946 ml, a gill
118 ml, a teacup three quarters of a cup, a wine glass 60 ml, a pound 453.6 g. Historical
names, such as saleratus for baking soda, resolve only during the import
(`data/kg/synonyms.yaml`).

## Known gaps

- **Rule 1 drops three recipes in four.** Most old ingredient lists name an ingredient without
  its amount ("butter"); the amount is in the method. A strict rule reads it from the method
  when the method states it plainly (ADR-043), right on 28 of 30 lines of a held-out sample.
  A recipe passes only when every missing amount is found, so few more recipes pass.
- **Rule 2 after knowledge graph v2.** Unknown names now drop 1,721 recipes, down from 3,135
  with v1 (ADR-040). What remains is mostly vague or compound ("oil", "fruit", "syrup", "fat",
  "piece of butter the size of an egg") or deliberately unresolved, and is listed in
  `report.json`.
- **Rule 4 waits for the nutrient table.** It weighs only the ingredients and units the
  project library uses, so a recipe with another one cannot be given an estimated yield.
  Knowledge graph v2 made many more recipes readable, and most of them drop here: 970, up
  from 476.
- **Not yet plannable.** The library has no vectors in `data/index/` and no relevance
  judgments; both come with the evaluation steps.

## Limitations

- The food is historical. Results show how the pipeline handles unfamiliar recipes, not how
  well it serves a modern client.
- Nutrient values come from modern FoodData Central foods standing in for old ingredients.
- Yields are mostly estimated from energy, not stated.
- The import keeps far fewer recipes than the archive holds, and so far no modern diet is
  well covered. Notes whose restrictions leave too few compliant recipes are reported as
  "library cannot support", never as system failures (ADR-023).
