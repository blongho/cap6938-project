# ADR-025: Nutrition from a committed ingredient table, built from recorded FoodData Central data

- Status: Accepted
- Date: 2026-10-19
- Resolves: how build step 6 links ingredients and converts units (implementation plan §5.5)

## Context and problem statement

The verifier needs energy and macronutrients for every recipe in a plan. Every recipe
ingredient is a knowledge-graph node, so the problem is linking each node to one USDA
FoodData Central (FDC) food and weighing the units recipes use: `piece`, `tbsp`, `can` and
so on, against FDC's per-100 g values.

Calling FDC while planning would make every plan wait on hundreds of calls. FDC allows about
1,000 requests an hour per key, and the library uses 174 ingredients. Offline runs would also
compute from different data than live runs. Linking is still a course topic (dense knowledge
representation and entity linking), so it must stay the thing that produces the links, and
its quality must stay measurable.

## Decision outcome

- **A committed table.** `data/nutrition/ingredients.jsonl` holds one row per ingredient the
  recipe library uses. Each row records:
  - the FDC food;
  - its nutrients per 100 g;
  - the weight in grams of each unit the recipes use with the ingredient, with the FDC
    portion that weight came from;
  - whether the linker or a reviewed override chose the food.

  Planning reads only this table and never calls FDC.
- **Built by codegen from recorded responses.** `uv run nox -s record -- nutrients` runs the
  linker live and records every FDC search and food it fetches under `data/fixtures/`. FDC
  data is U.S. public domain. Codegen rebuilds the table offline by replaying those fixtures.
  A drift test fails when the table and its sources disagree, so the table is reproducible
  from a fresh clone.
- **The naive linker.**
  - It searches SR Legacy, then Foundation, for the ingredient's label, then its aliases.
  - A hit must contain every word of the name.
  - The score rewards a description that leads with the name and adds few words.
  - The score prefers the raw form, because recipe quantities are weighed before cooking, or
    the canned form when recipes measure the ingredient in cans.
  - The score penalizes cooked, frozen, dried and similar forms.
  - The first of up to three candidates with complete nutrients that weighs every unit the
    recipes use wins. When none does, the first complete candidate is kept and its missing
    weights are reported.
  - The hybrid linker in step 10 replaces the scoring. Both are scored against the same gold
    links.
- **Energy from the best available method.** FDC energy comes from nutrient 208, or, for
  Foundation foods, Atwater specific (958) then general (957) factors. Fat falls back from
  204 to 298, and carbohydrate from 205 to 205.2. A food missing any of the four values is
  an answer, not an error: it is recorded, and the linker moves on to its next candidate the
  same way online and offline.
- **Unit weights from the food's own portions, never guessed.**
  - `tsp`, `tbsp` and `cup` use the same-named portion. Otherwise they use the density from
    the food's first volume portion. `ml` and `pinch` (a sixteenth of a teaspoon) always use
    that density.
  - `clove`, `slice` and `can` use the portion named by that word.
  - `piece` uses the first portion named by a configured word: medium, then whole, fruit,
    large.
- **Fail closed, close gaps by review.** An ingredient with no acceptable candidate, or a
  unit with no weight, stops the build with an error naming it. `data/nutrition/overrides.yaml`
  closes a gap with a reviewed choice and a reason. A choice is either a food, a named FDC
  portion, or a cited weight. Overrides are counted, so the linker's misses are reported
  rather than hidden.
- **Verification.**
  - A recipe's nutrients are summed per serving in `Decimal` and rounded half-to-even to
    0.1.
  - A plan day is held to the daily energy times the shares of the meal slots planned that
    day, within ±10%.
  - Macronutrients are checked on the average day, within ±10% of their target grams.
  - Each tolerance and share is a setting.
- **Plausibility.** Every library recipe's energy per serving must fall in a configured
  range for its meal type. A test enforces it, which closes ADR-021's pending check.
- **The key stays out of URLs.** The API key travels in the `X-Api-Key` header, so it never
  appears in logs, traces or fixtures.

**First build, 2026-10-19:**

- The naive linker's choice stands for 115 of the 174 ingredients (66%). 59 use a reviewed
  override.
- Most corrections share one cause: FDC's keyword search does not return the plain staple for
  a one-word name. A search for "Milk" lists crackers, desserts and sheep milk in its top 25,
  but not whole milk; "Rice" and "Oats" behave the same way. The linker can only choose among
  near misses.
- That retrieval failure is what the hybrid linker addresses.
- Five recipes were corrected at the source after the plausibility check.

### Considered options

1. **A committed table built from recorded responses.** Chosen.
2. **Call FDC while planning, with the cache.** Rejected for three reasons:
   - First plans would be slow.
   - The rate limit is reachable.
   - An offline run could differ from a live one.
3. **Hand-pick an FDC id for every ingredient.** Rejected: linking would become an
   evaluation-only exercise, and choosing 174 ids by hand would be slower than reviewing the
   linker's misses.
4. **Commit FDC's raw responses.** Rejected: the parsed results are all the table needs, and
   they are a fraction of the size.

### Consequences

- Good: planning is fast and identical online and offline, and the numbers trace back to
  FDC ids and portions.
- Good: the linker's quality stays visible as the share of ingredients needing an override.
- Bad: changing the linker or a setting needs a top-up recording before codegen can rebuild
  the table. The recorder reuses every recorded response, so a top-up fetches only new ones.
- Bad: the naive linker will make mistakes the plausibility range does not catch, such as
  one cheese for another. The gold links in step 8 measure that error, and the hybrid linker
  in step 10 is meant to reduce it.

### Revisit when

Revisit this decision if:

- recipes start to use ingredients outside the knowledge graph, which would need linking
  while planning;
- FDC changes its data types or nutrient numbers; or
- the hybrid linker makes overrides rare enough to drop.
