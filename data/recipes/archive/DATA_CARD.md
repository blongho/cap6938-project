# Data card: the archive evaluation library

> Edition 4, 2026-10-28, after the nutrient table learned the archive's ingredients and the
> title's main food became part of rule 3 (ADR-047). Counts come from `report.json`, which
> `nox -s archive` rewrites; this card is updated in the same change as a re-import.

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
| Recipes kept | 628 |
| By meal type | breakfast 153, lunch 51, dinner 32, snack 392 |
| By collection | canadian-kitchen 200, ye-old-american 172, louisiana-creole 106, filipino-kitchen 44, victorian-britain 33, jewish-kitchen 31, australian-table 28, chinese-kitchen 7, indian-kitchen 5, japanese-kitchen 1, west-indies 1 |
| Yields estimated | 626 of 628 |
| Kept recipes with an amount from the method | 3 |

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
| 1. Every ingredient line yields a quantity, a measure and a name, from the line or, under a strict rule, from the method | 14,872 |
| 2. Every name resolves to a knowledge-graph ingredient, historical synonyms included | 1,755 |
| 3. A title rule assigns a meal type, read from the dish itself | 1,859 |
| 3. Every meat, poultry or seafood the title names is listed, as itself or a kind of it | 18 |
| 4. The nutrient table weighs every line, so the recipe can be planned and a missing yield estimated | 359 |

The rules are applied in that order, so each recipe counts once, under the first rule it
fails. Historical measures become library units (`rules.yaml`): a quart is 946 ml, a gill
118 ml, a teacup three quarters of a cup, a wine glass 60 ml, a pound 453.6 g. Historical
names, such as saleratus for baking soda, resolve only during the import
(`data/kg/synonyms.yaml`).

Rule 3 reads the title only up to "for", "to serve with" or "to be served", so "Batter for
Meat Pie" and "Suet Pudding, to Serve with Roast Meat" are accompaniments, not dinners. It
then requires every main food the dish title names (`main_foods` in `rules.yaml`) to be
listed. Some source lists name only the sauce or the cure and leave the meat to the method:
"Chicken Country Captain" lists ghee, spices and twenty onions. Kept, it would be planned,
priced and counted as onions in ghee, so it is dropped. Foods joined by "or" are
alternatives ("Veal or Mutton Broth" needs one), and a food after "without" is not named.

Every ingredient and unit used by the recipes that pass rules 1 to 3 is written to
`needs.json`. The nutrient table links and weighs them where it can (ADR-047), and the ones
it cannot are listed in `data/nutrition/gaps.json`.

## Known gaps

- **Rule 1 drops three recipes in four.** Most old ingredient lists name an ingredient without
  its amount ("butter"); the amount is in the method. A strict rule reads it from the method
  when the method states it plainly (ADR-043), right on 28 of 30 lines of a held-out sample.
  A recipe passes only when every missing amount is found, so few more recipes pass.
- **Rule 2 after knowledge graph v2.** Unknown names now drop 1,721 recipes, down from 3,135
  with v1 (ADR-040). What remains is mostly vague or compound ("oil", "fruit", "syrup", "fat",
  "piece of butter the size of an egg") or deliberately unresolved, and is listed in
  `report.json`.
- **Rule 4 after the nutrient table learned the archive's needs.** 359 recipes still drop
  because an ingredient or unit could not be linked or weighed. Each one is listed in
  `data/nutrition/gaps.json`.
- **Few dinners.** Only 32 dinners pass, and some dishes filed as dinners are not meals
  ("Salted or Roasted Almonds", "To Stew Tangerine Oranges", "English Mince Meat"). The meal
  rule is a title rule, and it was not tuned recipe by recipe.
- **Plannable.** The library has its own vectors in `data/index/archive/` (`nox -s index`)
  and relevance judgments in `data/benchmark/relevance_archive.jsonl`.

## Limitations

- The food is historical. Results show how the pipeline handles unfamiliar recipes, not how
  well it serves a modern client.
- Nutrient values come from modern FoodData Central foods standing in for old ingredients.
- Yields are mostly estimated from energy, not stated.
- The import keeps far fewer recipes than the archive holds, and so far no modern diet is
  well covered. Notes whose restrictions leave too few compliant recipes are reported as
  "library cannot support", never as system failures (ADR-023).
