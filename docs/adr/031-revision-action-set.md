# ADR-031: The revision agent's action set, fixed by the scripted conversations

- Status: Accepted
- Date: 2026-10-19
- Refines: ADR-024, which named a starting action set and left its final form to the demo
  script

## Context and problem statement

ADR-024 said the demo conversation script would decide the final action set. Build step 8
wrote that script (`cv-001`, scenario 5) and 29 more conversations
(`data/benchmark/conversations.jsonl`). Writing them showed requests that the starting set
cannot express:

- "They eat out on Saturday night, so drop that dinner."
- "They're away Friday to Sunday."
- "He's decided to go vegan." This is a stricter diet, which `add_exclusion` can only
  approximate by excluding each food.

## Decision outcome

The action set is ten typed actions:

| Action | Effect | Safety |
|---|---|---|
| `swap_recipe(meal)` | Re-plan one meal, without the recipes rejected so far | Tightens |
| `remove_ingredient(meal, ingredient)` | Substitute or drop an ingredient in one recipe | Tightens |
| `add_exclusion(food)` | Exclude a food, and everything under it in the graph, from the whole plan | Tightens |
| `set_diet(diet)` | Change to a **stricter** diet only | Tightens |
| `set_energy(day or meal, direction)` | Move energy between days or meals within the profile's daily target | Neutral |
| `lock_recipe(meal)` | Keep a recipe through later re-plans | Neutral |
| `skip_meal(meal)` | Remove a planned meal; the day is checked against the slots still planned that day | Neutral |
| `explain(target)` | Answer from plan facts, with citations | None |
| `ask(question)` | Ask the dietitian a clarifying question | None |
| `relax(restriction)` | Remove an allergen or exclusion, or move to a looser diet | **Loosens: needs confirmation** |

- **Diet changes are split by direction.** `set_diet` accepts only a diet whose rules include
  the current one, so it can never loosen; a looser diet goes through `relax` and waits for
  the dietitian. The validation check is the same one the conversations use: omnivore forbids
  nothing, so every diet is stricter than omnivore.
- **Places in the week are named by day and slot**, with day 1 as Monday, the convention
  of the scripts and the gold states.
- **Grading uses the final state** (ADR-024). The gold state names excluded ingredients;
  kept, swapped, skipped and edited meals; days whose energy moves; the final diet and
  allergens; every loosening and whether it was confirmed; and how many turns deserve a
  question. The shape is in `GoldFinalState` (`domain/models.py`).

### Considered options

1. **Add `skip_meal` and a tighten-only `set_diet`.** Chosen.
2. **Express skipped meals as `set_energy` to zero.** Rejected: a meal with no recipe is not a
   meal with a tiny portion, and the shopping list would still need the recipe.
3. **One `set_diet` that can loosen, guarded by confirmation.** Rejected: the asymmetric
   safety rule is easier to verify when no tightening action can ever loosen.

### Consequences

- Good: every request in the 30 scripts maps onto one or more typed actions, and the scripts
  use all ten.
- Bad: two more actions to build and test in step 9.

### Revisit when

Revisit this decision when a dietitian's review of the scripts, or the live agent's failure
taxonomy, shows a common request that no action expresses.
