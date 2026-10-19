# ADR-030: Day-level portion balancing, and no week outside tolerance is ever `ok`

- Status: Accepted
- Date: 2026-10-19

## Context and problem statement

Step 7 turns a proposal into a `PlanResult`, whose status must follow the fail-closed rule
(CLAUDE.md rule 2). Step 5 left a known gap. Portions are capped at two servings, so a day
whose recipes are light can miss its energy target: day 5 of scenario 1 was 11% under. The
repair loop that swaps recipes is build step 9.

## Decision outcome

- **Days are balanced within the portion step.**
  - Each meal is first scaled to its own slot's share, as before.
  - A day outside the energy tolerance then moves one meal one quarter step at a time,
    always the step that brings the day closest to its target, until no step helps.
  - A day already within tolerance is left alone.
  - Scenario 1's day 5 now meets its target; its average day is 1,589 kcal against 1,620.
- **Every outcome is a status** (`pipeline.py`):
  - **`needs_clarification`:** a parse error or open questions, with the questions in
    `details`;
  - **`infeasible`:** too few safe recipes, or any deviation beyond tolerance after
    balancing; `details` names each failing day or macronutrient and by how much;
  - **`error`:** a final safety re-check that finds a forbidden ingredient (the plan is
    withheld), or an external failure after retries (with its code);
  - **`ok`, degraded:** a store failure or a missing store key. The list and its CSV remain,
    and a warning says why there are no matches.
- **Until the repair loop exists, any deviation makes the week `infeasible`.** Two of the
  ten development notes end there: dev-003 is 32% short of its protein target and dev-004
  has a day 20% under on energy.

### Considered options

1. **Balance days, and treat any remaining deviation as `infeasible`.** Chosen.
2. **Return `ok` with deviation warnings until step 9.** Rejected: it breaks the fail-closed
   rule.
3. **Build the repair loop now.** Rejected: it belongs with the reranker in step 9, which
   ranks the replacement candidates.

### Consequences

- Good: no off-target plan is called `ok`, and scenario 1 meets every target.
- Bad: some notes that a swap would fix end `infeasible` until step 9.

### Revisit when

Revisit this decision when the repair loop lands in step 9, which adds swaps before
`infeasible`.
