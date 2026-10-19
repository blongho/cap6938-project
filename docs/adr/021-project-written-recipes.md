# ADR-021: Project-written recipes, authored as YAML and checked against the knowledge graph

- Status: Accepted
- Date: 2026-10-19
- Resolves: the recipe-source item in implementation plan §12 and project plan §9

## Context and problem statement

Build step 2 needs 150 or more recipes with structured ingredients and quantities. The
repository will become public, so only redistributable recipes may be committed (ADR-006).
The candidate sources each had a problem:

| Source | Problem |
|---|---|
| USDA standardized recipes (Child Nutrition Recipe Box, Team Nutrition) | Kitchen-tested, but the license is unclear. Many were written by state agencies or contractors, and the Institute of Child Nutrition marks its site "All Rights Reserved". They are school portions in institutional units. |
| MyPlate Kitchen | Mostly federal and public domain, but it mixes in recipes from outside developers, so each recipe needs its own provenance check |
| Recipe1M, RecipeNLG, Food.com | Restricted to research use, so they cannot be committed |
| Recipes written for the project | No license question, and coverage can be designed. Not kitchen-tested. |

## Decision outcome

The project writes its own recipes, licensed CC BY 4.0. MyPlate Kitchen recipes may be added
later as a second source, after a per-recipe provenance check. The decision was taken on
2026-10-19.

**Authoring.** Recipes live in `data/recipes/project/`, one YAML file per meal type. Each
file states its source and license once. An ingredient is written
`[quantity, unit, name]` or `[quantity, unit, name, note]`. The name must be a
knowledge-graph name, and preparation and variety go in the note ("rolled", "red, diced").
Units come from a closed list (`g`, `ml`, `tsp`, `tbsp`, `cup`, `piece`, `clove`, `can`,
`slice`, `pinch`) that the shopping-list builder will convert. Recipes carry no method text.
The model has an optional `steps_url`, which is unused for now.

**Normalization.** Codegen builds `data/recipes/recipes.jsonl` from the sources, and a drift
test keeps it current. Each ingredient line gets the knowledge-graph id it resolves to. The
build fails closed with a message naming the file, recipe and ingredient when:

- an ingredient does not resolve,
- a license is not on the allowlist (`CC-BY-4.0`, `CC0-1.0`), or
- an id repeats.

**Coverage**, checked by tests that run the real reasoner:

- Every restrictive diet and every allergen class leaves at least 10 compliant recipes for
  each of breakfast, lunch and dinner, and at least 8 snacks. That is enough to plan a week
  without repeats.
- The demo's hidden-allergen cases are present and caught: whey in protein pancakes, pine
  nuts in pesto, sesame in hummus, and anchovy in Caesar dressing.

The first release has 163 recipes. Counting recipes that serve more than one meal, there are
40 breakfasts, 56 lunches, 75 dinners and 35 snacks. Building them added one ingredient to the
graph: cardamom.

**What "verified" means here.** The pipeline never trusts a recipe for safety or nutrition.
The knowledge graph checks every ingredient, and USDA FoodData Central supplies the numbers
in build step 6. A recipe counts as verified once it:

- passes the schema, the license allowlist and ingredient resolution;
- has a per-serving energy that the nutrition step finds plausible (from step 6);
- belongs to a sample the author has spot-checked.

The recipes were drafted with an AI coding assistant, and the data card will say so.

### Consequences

- Good: no license question, and coverage of every diet and allergen is designed and tested.
- Good: the vocabulary of recipes and knowledge graph stays aligned, because an unknown
  ingredient cannot be committed.
- Bad: quantities are plausible but not kitchen-tested. Implausible recipes are expected to
  surface in step 6 and are fixed at the source.
- Bad: there is no cooking method. The demo shows ingredients, not instructions.

### Revisit when

The nutrition step flags recipes as implausible, the author's spot-check finds problems, or
MyPlate Kitchen recipes are added.
