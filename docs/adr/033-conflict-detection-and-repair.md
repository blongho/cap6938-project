# ADR-033: Conflict detection before planning, and a repair loop before `infeasible`

- Status: Accepted
- Date: 2026-10-19
- Supersedes: ADR-030's rule that any deviation is `infeasible` until a repair loop exists.
  Its day balancing stands.

## Context and problem statement

Two gaps remained after build step 7:

- **Too few safe recipes.** A profile with too few safe recipes failed inside selection with
  a bare "too few recipes". Demo scenario 3 instead calls for a question that names what to
  relax: "Vegan, 2,800 kcal, no legumes, nuts or soy".
- **Off-target weeks.** Any week outside the nutrition tolerance was `infeasible`. On the 40
  dev notes, 15 ended that way, most with one dinner too light even at two servings.

## Decision outcome

**Conflict detection** (`planner/feasibility.py`) runs before retrieval, over the whole
library. It checks two things:

- every planned slot has enough safe recipes for its days, and the slots together have
  enough different recipes;
- the safe recipes can reach the day's energy at the largest portion, and stay under it at
  the smallest, within tolerance.

When a check fails, each restriction is relaxed in turn: an allergen, an exclusion, or the
diet to the next looser one. Those whose relaxation alone would make room are named in the
question, the most helpful first.

- **The question is a template.** The plan (§5.1) let the language model phrase it. A
  template keeps the question deterministic, offline and testable, and the agent can still
  rephrase it in conversation.
- **The graph gains a `legume` family node** over pulses, soybean, peanut, peas and green
  beans, so "avoids all legumes" is one exclusion that fails closed on soy and peanut too.
- **Retrieval widens when needed.** It retrieves every recipe of a slot when the first 50
  hold fewer safe ones than the slot needs, so the count the check promised is reachable.

**The repair loop** (`planner/repair.py`) runs after portions, for at most
`NUTRICART_PLANNING__REPAIR_ROUNDS` rounds (default 2).

- **Days off their energy target.** For each such day, worst first, it tries the day's
  unlocked meals against the next `NUTRICART_PLANNING__REPAIR_CANDIDATES` (default 10)
  unused safe candidates of their slot. It re-portions the day and keeps the swap that
  brings the whole week closest to its targets.
- **Macronutrient averages.** A missed average gets up to one swap per planned day in each
  round, because one swap moves a weekly average little.
- **Repair never adds risk.** It never adds an unsafe recipe or a repeat, and it keeps the
  main protein varied between neighbouring days.
- **The outcome.** A week still outside tolerance is `infeasible`, with each failing day or
  nutrient. `MealPlan.repair_rounds` records the rounds used.

On the 40 dev notes, `ok` rose from 18 to 32 and `infeasible` fell from 15 to 1 (dev-003: a
vegan, sesame-free week at 1,600 kcal stays 21% short of its 20% protein target). The other
7 still ask, as they should.

### Considered options

1. **A library-wide check with single relaxations, and greedy swap repair.** Chosen.
2. **An exact optimizer (integer programming) over the whole week.** Rejected for now: a new
   solver dependency, slower, and harder to explain one swap at a time. Revisit if greedy
   repair leaves many dev weeks infeasible.
3. **Let the language model pick replacement recipes.** Rejected by ADR-001.

### Consequences

- Good: scenario 3 asks the right question. Most off-target weeks are repaired, and every
  repair keeps the safety and variety rules.
- Bad: the check names single relaxations only. When two must change together, it can say
  only that no single relaxation is enough.
- Bad: repair is greedy and bounded, so a solvable week can still end `infeasible`.

### Revisit when

Revisit this decision when the test-split numbers show many infeasible weeks that an exact
optimizer would solve, or when dietitians want relaxations suggested in pairs.
