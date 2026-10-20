# ADR-034: How the revision agent runs: a flat decision schema, tools that re-plan, sessions in memory

- Status: Accepted
- Date: 2026-10-19
- Refines: ADR-024 (the agent) and ADR-031 (its ten actions), which left these choices to
  build step 9

## Context and problem statement

ADR-024 decided that the language model chooses typed actions over the pipeline's tools, and
ADR-031 fixed the ten actions. Building them required choices that neither ADR made:

- the schema the model answers in;
- how an action changes a week without the model editing it;
- what "lighter" means when portions move in quarter servings;
- where sessions live, and how offline mode replays a conversation.

## Decision outcome

**The model answers with one flat decision.**

- `AgentDecision` has the action and nullable fields for day, slot, food, diet, direction,
  restriction and text. Strict decoding handles a flat object with no nested union reliably.
- Code turns each decision into one of the ten typed actions, a discriminated union, and
  validates it before it runs.
- A decision that is malformed, lacks a field, names an eighth day or repeats an action
  already run in the turn is not run. The model is told why, within the turn's budget.

**One turn is a bounded loop** (`agent/loop.py`).

- **Each step** sends the plan, the last `NUTRICART_AGENT__HISTORY_TURNS` turns, the request
  and the turn's results so far. Requests and results travel in tags, as data.
- **The budget.** A turn runs at most `NUTRICART_AGENT__MAX_ACTIONS_PER_TURN` actions
  (default 4); `ask` ends it at once.
- **A failed model call** ends the turn with what was done and says so.
- **An unrecorded request** offline ends the turn with a message that free text needs live
  mode, and leaves no trace in the history, so recorded requests that follow still match.

**Every change re-plans through the planner** (`agent/tools.py`).

- **`PlanEdits` describe the revised week:** fixed and locked meals, skipped meals, rejected
  recipes, energy shifts, a wish for one meal, and substituted recipes.
- **The planner fills the rest** and runs the full chain: feasibility, retrieval, the
  knowledge-graph filter, reranking, portions, repair, the verifier and the final safety
  re-check. Each version therefore passes the same fail-closed `PlanResult` gate as a
  first plan.
- **Tightening applies at once.** `add_exclusion` and a stricter `set_diet` re-plan every
  meal they make unsafe, locked or not, and say which locks they lifted.
- **`relax` only records a pending confirmation.** Only `NutriCartService.resolve`, called
  from the dietitian's click, applies or drops it. No action can confirm.
- **`swap_recipe` rejects the old recipe for the session.** A wish ("something with
  chicken") prefers candidates tagged with, or containing, what was asked, through the
  graph.
- **`remove_ingredient`** substitutes the safe `is_a` sibling closest in nutrients per
  100 g, in the same weight, or drops the line. It makes a variant recipe, `<base>_v<n>`,
  which is checked like any other.
- **`set_energy` shifts a meal's share of the day's energy**, in steps of
  `NUTRICART_AGENT__ENERGY_STEP_PCT`.
  - **The default step is 25%.** Below 23%, a meal's old energy can stay within the 10%
    tolerance of its new target and its portion does not change.
  - **`balance` moves the difference in whole steps.** The steps go to the unshifted meals
    with the most room, because a thin spread changes no quarter-serving portion.

**Learning from rejections.**

- **Relevance feedback.** Rejected recipes push their slot's query away (Rocchio, weight
  `NUTRICART_AGENT__FEEDBACK_WEIGHT`, 0 for ablation A7).
- **The pattern question.** When `NUTRICART_AGENT__PATTERN_REJECTIONS` rejected recipes have
  main proteins under one graph node, the agent is told to ask about excluding it, and the
  UI shows the question with a button. The most specific node is named, and each is asked
  about once.

**Attention routing** flags at most `NUTRICART_REVIEW__MAX_FLAGGED` meals, most important
first:

- a substitution;
- a day near the tolerance edge;
- no matched preference.

An open intake question cannot be tied to a planned meal, because a profile with open
questions is never planned.

**Sessions live in memory** (`agent/session.py`).

- **The store** keeps `NUTRICART_AGENT__MAX_SESSIONS` sessions and drops the least recently
  used one first.
- **A session holds** every version with a diff (meals, list items, the average day),
  pending confirmations, the conversation and the agreed changes.
- **Approval** is one action on a plan that passed every check, and export requires it.
  Any later change withdraws it.
- **"Add to note"** returns the intake note with the changes appended. Nothing persists.

**Offline replay.**

- **What is recorded.** Each model request is one keyed fixture, as for parsing.
  `nox -s record -- conversations` replays the scripted conversations against the live
  agent and records each request. It stops a conversation at its first failed call, because
  a partly answered turn would change every later request.
- **The demo's script.** Offline, the chat offers the demo script's requests as suggestions
  (`cv-001` for scenario 5); the recipe buttons work in every mode.
- **Recordings go stale.** Any change to planning, the tools or the prompts that changes a
  request makes the scenario 5 test fail, and the script is recorded again.

**Explanations are plan facts.**

- `explain` gathers facts with bracketed ids: the recipe, its rank and signals, protein
  sources, ingredients, the graph's verdict and, when asked, a food check.
- The model answers from them, and the UI shows the facts under the answer.
- Checking each cited claim is step 10's RAG work.

### Considered options

1. **A flat decision, tools that re-plan with edits, sessions in memory.** Chosen.
2. **A nested discriminated union as the model's schema.** Rejected: strict decoders handle
   unions of objects less reliably, and a flat object lets code say exactly which field is
   missing.
3. **Tools that edit the week directly** without re-planning. Rejected: every edit would
   need its own safety and nutrition checks, and could skip the gate.
4. **Persisted sessions.** Rejected by ADR-024: it would mean storing health information.

### Consequences

- Good: the agent can only reach the plan through tools that re-plan safely. The asymmetric
  rule is checked by a property test over random action sequences.
- Good: buttons and the scripted demo work offline, with no model.
- Bad: a recorded conversation goes stale with any change upstream, and recording is slow
  on Groq's free plan, about one request every 20 seconds.
- Bad: quarter-serving portions make energy changes coarse, so a "lighter" day moves by a
  whole step.

### Revisit when

Revisit this decision if:

- ablation A6 shows the loop adds little over single-step edits;
- re-recording becomes the bottleneck of changes upstream;
- dietitians want finer energy steps than quarter servings allow.
