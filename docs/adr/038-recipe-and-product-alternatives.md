<!--
SPDX-FileCopyrightText: 2026 Longho Bernard
SPDX-License-Identifier: CC-BY-4.0
-->

# ADR-038: Recipe and product alternatives the dietitian can pick

- Status: Accepted
- Date: 2026-10-20
- Refines: ADR-031 (the action set) and ADR-027 (the shared matcher)

## Context and problem statement

The planner ranks every safe recipe for a slot, and the matcher scores up to ten products
per item, but each kept only its best choice. **Swap** took the next-ranked recipe without
showing it, and a product could not be changed at all. The author asked to see and pick
alternatives for both.

## Decision outcome

- **Recipes.** `service.alternatives(session, day, slot)` returns the planner's own ranking
  for the slot (`Planner.ranking`), without recipes already in the week or rejected in the
  session, best first, up to `review.alternatives` (3). Each comes with its reranker
  signals, which the review card shows as the reasons for its rank.
- **Picking one is a swap.** `swap_recipe` gains an optional `recipe_id`. The tool places
  that recipe as a fixed meal, rejects the one it replaces, and re-plans, so the pick passes
  the full safety check like any meal. A recipe for another meal type, or one rejected
  earlier, is refused. The action set stays at ten actions, and the agent's decision schema
  is unchanged: only the page sets `recipe_id`.
- **Products.** The matcher keeps the next `commerce.alternatives` (2) candidates of the same
  search on each match, best first. They cost no extra calls. `service.choose_product`
  makes the chosen one the match, keeps the one it replaced as an alternative, recomputes the
  cost, and records a new plan version, which also withdraws approval.
- **Kroger's terms.** Alternatives are store content like the chosen product: they stay in the
  session and never reach the CSV (ADR-022).

### Considered options

1. **Alternatives from the existing ranking and search, picked through existing paths.**
   Chosen.
2. **A new action for picking a recipe.** Rejected: it would change the fixed action set,
   and a swap already does everything a pick needs.
3. **Searching again for product alternatives.** Rejected: the search that chose the product
   already returned them.

### Consequences

- Good: the dietitian sees what else the planner would choose and why, which also makes the
  reranker's work visible.
- Bad: the page computes a meal's alternatives only when asked, so each request ranks the
  slot again, which takes milliseconds.

### Revisit when

The simulated reviewer (step 11) shows whether alternatives shorten the way to approval.
