# ADR-023: A second, external recipe library from open-recipe-archive, used only for evaluation

- Status: Accepted
- Date: 2026-10-19
- Extends: ADR-021, whose project-written library stays the default for the demo and tests

## Context and problem statement

ADR-021 made the recipe library project-written. Its recipes were drafted for this project,
and their coverage was designed around the knowledge graph. Results measured on that library
alone invite two objections. The library might have been shaped, knowingly or not, to suit
the system. And no one else can compare against it, because it exists only here. Evaluation
needs a second library that someone else wrote, that the project does not pick by hand, and
that anyone can obtain.

A fresh clone must replay the evaluation tables exactly, without keys (project plan §10,
ADR-006). The replay depends on committed normalized recipes, recipe vectors (ADR-017) and
recorded model replies (ADR-020), so the second library must allow redistribution.

Two candidates were examined on 2026-10-19:

| | open-recipe-archive | RecipeNLG |
|---|---|---|
| Content | 54,843 recipes in 31 collections taken from public-domain cookbooks. About 18,000 are in English, from books published between 1796 and the 1910s. | About 2.2 million recipes: Recipe1M+ plus about 1.6 million scraped from recipe websites |
| License | Unlicense. Each recipe is marked public domain and records its book, author, year and Project Gutenberg URL. | Non-commercial research and teaching only. Access is granted on request by Poznań University of Technology, and the data may be shared only with people who accept the same terms. |
| Can be committed | Yes | No. That covers the recipes and anything derived from them that reproduces their text, such as vectors or recorded replies. |
| Structure | A title, plus ingredient lines and directions as Markdown text. Quantities are written in words ("a quart of milk", "three table-spoonfuls of flour"). There is no meal type and no yield. | Ingredient lines with quantities, extracted ingredient names, directions and a source link. There is no meal type. |
| Kitchen-tested | Partly. *The Boston Cooking-School Cook Book* (1896, 1,776 recipes) came out of a cooking school. | No. The recipes are user-submitted web recipes. |
| Standing | A new repository with a single maintainer | Published at INLG 2020 and widely cited |
| State of the source | Pinned at commit `ae3bd2c009a8899dfe63b9166fa98ae3fa8041a8` | See below |

**The state of RecipeNLG, checked 2026-10-19** at <https://github.com/Glorf/recipenlg/issues>:

- The repository was last pushed on 2022-03-07. All three open issues are unanswered.
- [#8](https://github.com/Glorf/recipenlg/issues/8), opened 2026-09-21: the dataset download
  at <https://recipenlg.cs.put.poznan.pl> has returned "Internal Server Error" for several
  weeks. The issue's author says they evaluated an EMNLP 2026 paper (arXiv 2609.01246) on a
  RecipeNLG subset. Because of the outage, their readers cannot rebuild that subset to
  reproduce the results.
- [#6](https://github.com/Glorf/recipenlg/issues/6), opened 2022-06-22: there is no official
  train/validation/test split. It is unclear whether Recipe1M's validation and test recipes
  appear in the RecipeNLG training data.
- [#7](https://github.com/Glorf/recipenlg/issues/7), opened 2025-03-01: the published NER
  model does not load in current spaCy.

The landing page responded on 2026-10-19 (HTTP 200). The download sits behind the license
form, which was not submitted, so the error reported in #8 was not reproduced here.

A rough probe of the English archive collections, against the knowledge graph as it stood,
resolved every ingredient in 4,671 recipes. Of those, 3,537 were vegetarian, 2,346
gluten-free and 543 vegan. Meal types, units and yields were not yet considered.

## Decision outcome

The evaluation uses two recipe libraries. The decision was taken on 2026-10-19.

- **The project library** (ADR-021) stays the default. The demo, the tests and tuning on the
  dev split all use it.
- **The archive library** is a one-way import of open-recipe-archive at the pinned commit,
  used only for evaluation. It is kept at arm's length: no recipe in it is written, edited or
  picked by hand, and no setting is tuned on it.

**Import.** The importer reads the English collections at the pinned commit. It checks each
input file's SHA-256 against a committed manifest, applies a fixed selection rule, and writes
`data/recipes/archive/recipes.jsonl` in the `Recipe` schema. A recipe is kept only when all
of the following hold:

1. Every ingredient line yields a quantity, a unit and a name. Historical measures are
   converted into the existing closed unit set: "a quart" becomes 946 ml and "a quarter of a
   pound" becomes 113 g. Water, and salt or pepper "to taste", may go without a quantity.
2. Every name resolves to a knowledge-graph node. Historical names are added to the graph as
   synonyms of the modern ingredient, such as "saleratus" for baking soda and "sweet milk"
   for milk. Each synonym carries a citation, as ADR-015 requires.
3. A committed keyword rule on the title assigns a meal type. A recipe that no rule matches
   is dropped. Each kept recipe records which rule assigned its type.
4. The recipe states a yield, or one can be estimated. The estimate divides the recipe's
   total energy, computed from FoodData Central in step 6, by the meal type's reference
   energy, then rounds and clamps the result to 1–12. Each estimated yield is marked as such.

Every row keeps the archive's provenance: collection, book, author, year and Gutenberg URL.
Its license is `Unlicense`, which joins the allowlist. Its `steps_url` points at the recipe
in the archive at the pinned commit, so the method can be read there.

- The importer reports how many recipes each rule dropped, and those counts go into the
  data card.
- `NOTICE` gains an attribution for the archive and its source books when the import lands.
- The normalized file, its vectors and the manifest are committed, so a fresh clone needs no
  network. Re-running the import needs the network and must reproduce the file
  byte-for-byte.

**Freeze.** Three things are frozen before the first test-split run in M4′: the selection
rule, the synonyms added for the archive, and the meal-type keyword rules. Changing any of
them after that means re-running every reported configuration on the archive.

**Reporting.**

- Every component table and end-to-end table shows both libraries side by side, for every
  configuration from A0 to A5.
- Graded retrieval relevance is annotated on both libraries, for the same 30 notes.
- The archive's coverage per diet and per allergen is reported next to its results. Some
  notes' restrictions leave the archive with fewer compliant recipes than ADR-021's coverage
  threshold. Those notes are reported as "library cannot support" and left out of the
  archive's task-success rate. They are not counted as system failures, and the archive is
  not padded to fill the gap.
- The limitations section says three things:
  - The archive is historical.
  - Its nutrient values come from modern FoodData Central foods standing in for old
    ingredients.
  - RecipeNLG, the established modern corpus, was ruled out by its license and by the state
    of its distribution, with the issues above cited (see `docs/REPORT_NOTES.md`).

### Considered options

1. **Both libraries, with the archive used only for evaluation.** Chosen.
2. **The archive as the only library.** Rejected:
   - Its coverage of modern diets is thin: 543 vegan candidates, mostly side dishes.
   - It lacks the demo's hidden-allergen cases.
   - Every demo recipe would be historical.
3. **RecipeNLG for evaluation.** Rejected:
   - Its license forbids committing the recipes or anything that reproduces them, so the
     evaluation could not replay from a fresh clone.
   - Each reader would have to request access, and the download has been reported broken
     since September 2026 (#8).
   - Its advantage as an established benchmark is weaker than it looks, because it has no
     official split (#6).
4. **The project library only.** Rejected: every result would rest on recipes written for
   the system under evaluation.

### Consequences

- Good: the system is evaluated on recipes it did not shape. A rule chooses them, not a
  person, and anyone can rebuild the library from a pinned public commit.
- Good: the whole evaluation still replays from a fresh clone, with no keys and no network.
- Good: every archive recipe traces back to a printed public-domain book.
- Bad: the food is historical. Archive results show how the pipeline handles unfamiliar
  recipes, not how well it serves a modern client.
- Bad: archive results cannot be compared with published results on RecipeNLG.
- Bad: the import costs about 1.5–2 days in M3′. The work is parsing quantities written in
  words, converting old measures and adding historical synonyms to the graph.
- Bad: relevance annotation doubles. The committed index grows by about 1.5 KB for each
  archive recipe (384 float32 values).
- Bad: many yields are estimated rather than stated.
- Bad: the source has a single maintainer. Pinning the commit and committing the normalized
  output confine that risk to future re-imports.

### Standards followed

- SPDX license identifiers on every row.
- Datasheets for Datasets (Gebru et al., 2021) for the data card's sections on composition,
  collection and preprocessing.
- Sources pinned by commit hash, with a SHA-256 for each input file.

### Revisit when

Revisit this decision if:

- RecipeNLG or another modern corpus becomes available under terms that allow
  redistribution;
- open-recipe-archive is withdrawn or relicensed; or
- the import keeps too few recipes per diet to report most notes.
