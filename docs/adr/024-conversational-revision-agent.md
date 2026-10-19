# ADR-024: A conversational revision agent that edits the plan through typed actions

- Status: Accepted
- Date: 2026-10-19
- Refines: ADR-001. The LLM still never selects recipes or decides safety.

## Context and problem statement

The instructor's feedback on the proposal was: *"If it is just prompting an LLM in the end,
this may get a lower score."* The project is on the course's **Agent Track**, which is graded
as follows:

| Criterion | Weight |
|---|---|
| Difficulty level | 30% |
| Code runnability | 30% |
| Presentation, demo and usable system | 20% |
| Uses course learning | 20% |

ADR-001 answers the feedback by taking recipe selection away from the LLM. That leaves a
fixed pipeline with one LLM call at each end. On an agent track, a fixed pipeline invites the
opposite objection: it is a workflow, not an agent.

The real job also needs more than one pass. Clients rarely state all their likes and
dislikes at intake. Preferences surface when the client sees the proposed recipes ("she
won't eat that"). The dietitian then revises the plan and signs it off. A system that
produces a plan for the dietitian to read and correct by hand works like a manual.

## Decision outcome

NutriCart becomes a **drafting assistant with a revision loop**. It proposes a plan, the
client reacts, the dietitian revises it through buttons or conversation, and the dietitian
approves it. The dietitian is the only user, and relays the client's feedback. The decision
was taken on 2026-10-19.

### The agent and its tools

The pipeline's steps become the agent's tools:

- parse
- retrieve and filter
- check against the knowledge graph
- select and scale portions
- verify nutrition
- build the shopping list
- match products
- explain

The LLM decides which action comes next, based on the dietitian's request and the tools'
results. It never edits the plan directly. Each action is one of a closed, typed set and is
validated before it runs:

| Action | Effect | Safety |
|---|---|---|
| `swap_recipe(slot)` | Re-plan one slot, without the recipes rejected so far | Tightens |
| `remove_ingredient(slot, ingredient)` | Substitute or drop an ingredient in one recipe | Tightens |
| `add_exclusion(food)` | Exclude a food from the whole plan | Tightens |
| `set_energy(day or slot, change)` | Change an energy share within the profile's bounds | Neutral |
| `lock_recipe(slot)` | Keep a recipe through later re-plans | Neutral |
| `explain(target)` | Answer "why this recipe?" from plan facts, with citations | None |
| `ask(question)` | Ask the dietitian a clarifying question | None |
| `relax(restriction)` | Remove an allergen or exclusion, or widen a limit | **Loosens: needs confirmation** |

This set is the starting point. The demo conversation script (see "Next step" below)
decides its final form. Each turn runs at most a configured number of actions. After each
action, the tool results go back to the LLM, so the agent can react to them. For example,
making Tuesday lighter pushes the weekly total down. The agent sees this in the verifier's
result and decides whether to rebalance the week, accept the result, or ask. A turn ends
with a reply that states what changed.

Actions are produced through the same strict structured output the intake parser uses
(ADR-020), as a discriminated union. Provider-native tool calling is not used. Every step is
therefore one keyed request that records and replays like the parser's fixtures.

### Safety

- The fail-closed `PlanResult` gate stands between the agent and every plan version.
  Nothing the agent does can produce `status="ok"` with a forbidden ingredient.
- **Asymmetric safety.** Actions that tighten restrictions apply immediately. `relax`
  changes nothing until the dietitian confirms it in the UI. The LLM cannot confirm on the
  dietitian's behalf.
- The dietitian's own edits are checked too. Swapping in a recipe that breaks the profile is
  blocked, and the knowledge-graph path is shown. The only way to allow it is to change the
  profile, which needs confirmation. There is no override for a single recipe.

### Plan versions

Each turn produces a new version of the plan. The reply shows how one edit cascades through
the plan:

- the recipes replaced;
- the shopping-list items added and removed;
- the change in nutrition against the targets.

Versions last for the session only. Keeping client profiles or plan history across sessions
would mean handling real health information, and that stays out of scope. "Remember this for
future plans" is handled as **"add to note"**: at the end of the session, NutriCart produces
the intake note with the changes appended, and the dietitian keeps it in their own records.

### Buttons for the common path, conversation for the rest

Each recipe card offers approve, swap and remove-ingredient. These are deterministic and
need no LLM, so they work fully offline. The conversation handles what buttons cannot
express: "nothing too spicy", "she eats out on Fridays", "why this one?"

### Learning from rejections

A rejected recipe is never proposed again in the session.

- Each rejection moves that meal type's query vector away from the rejected recipe's
  embedding (Rocchio relevance feedback, with a configured weight).
- When a configured number of rejections share an ancestor in the knowledge graph (three
  fish dishes share *fish*), the agent asks: "She has turned down three fish dishes. Exclude
  fish?" It asks rather than acts, because the pattern is an inference, not something the
  dietitian said.

The knowledge graph finds the common ancestor, and the LLM only phrases the question.

**Substitution.** `remove_ingredient` draws its candidates from the knowledge graph: the
ingredient's siblings under the same `is_a` parent, ranked by how close their FDC nutrient
profiles are. The reasoner vetoes candidates that break the profile, and the verifier
re-checks the recipe.

### Approval

The plan arrives as a proposal, and the dietitian approves the whole plan in one action.
Recipe-by-recipe approval would turn review into a manual and invite rubber-stamping, so
NutriCart instead flags a configured number of recipes worth a second look. A recipe is
flagged for any of these reasons:

- its preference match is low;
- its nutrition is near the tolerance edge;
- it contains an ingredient tied to an open question from intake;
- it was changed by a substitution.

The approve button shows how many flagged recipes are still unopened, but it does not block.
The shopping list and product matches appear marked as drafts. Export and the optional cart
require an approved plan.

### Modes

- **Live mode** accepts any request.
- **Offline mode** replays recorded turns. The UI offers the scripted demo turns as
  suggestion chips. It answers any other free-text request by saying that free text needs
  live mode, and does not fail with a cache miss.
- Buttons work in every mode.

### Settings

Every limit is a setting with an environment override (ADR-011):

- actions per turn;
- recipes flagged for review;
- the feedback weight;
- the number of rejections that triggers a pattern question.

### Evaluation

- **30 scripted revision conversations,** split into dev and test. Each scripted client has
  dislikes the intake note does not mention. Results are graded on the **final plan state**,
  never on the wording: what is excluded, what each slot contains, and which confirmations
  are pending. τ-bench grades the same way.
- **A simulated reviewer.** This deterministic rule rejects any proposed recipe that contains
  a hidden dislike, resolved through the knowledge graph, and approves everything else. It
  counts the actions needed to reach an approved plan.
- **Metrics:**
  - final-state success, and pass^k with k = 5;
  - actions to approval;
  - the ask-or-act policy: how often it asks on labelled ambiguous turns, and how often it
    acts on clear ones;
  - scope accuracy: whether the edit was meant for one slot, one recipe or the whole plan;
  - cost and latency per turn;
  - loosening without confirmation, which must be zero.
- **New ablations:**
  - **A6**, single-step edits: one LLM call maps each request to its edits, and no tool
    results go back to the model. A6 isolates the agent loop.
  - **A7**, no relevance feedback. A7 isolates learning from rejections.
- **Property test.** Hypothesis generates random sequences of actions and confirmations and
  checks two things. No sequence yields `status="ok"` with a forbidden ingredient, and no
  `relax` changes the profile without a confirmation.

### Schedule

The Nov 1 milestone is unchanged: scenario 1 runs end to end, with no conversation. The
steps being built now are the agent's tools, so none of that work is wasted. The agent, the
review cards and relevance feedback are M3′ work in build step 9. The scripted conversations
are part of step 8, the simulated reviewer is part of step 11, and A6 and A7 run in step 12.

### Considered options

1. **A revision agent over typed actions, with buttons for common edits.** Chosen.
2. **Keep the fixed pipeline and add more review screens.** Rejected: it does not answer
   "is this an agent?", and review without editing works like a manual.
3. **Let the LLM edit the plan directly (free-form JSON plan out).** Rejected: it breaks
   ADR-001. Every edit would need the whole plan re-validated, with no typed record of what
   changed.
4. **Provider-native tool calling.** Rejected for now. Strict structured output already
   records and replays. Native tool calling would add a provider-specific message format to
   the fixture keys.
5. **Clients use NutriCart directly, with role-based edit rights.** Parked. A second user
   doubles the UX and splits the safety argument. The asymmetric rule would become a role
   rule: clients tighten, and only dietitians loosen.

### Consequences

- Good: the LLM has a real agent's job, choosing actions in response to tool results.
  Safety stays symbolic, so the project answers both "just prompting?" and "is it an
  agent?".
- Good: the demo shows the core product loop, in which a dietitian revises a plan through
  conversation and sees every effect checked.
- Good: the recommendation, agents, RAG and neuro-symbolic topics each do measurable work
  (A6, A7, groundedness of "why" answers, the asymmetric-safety invariant).
- Good: buttons and scripted turns keep the offline demo fully runnable.
- Bad: M3′ gains a substantial component and 30 annotated conversations, on top of a full
  schedule.
- Bad: offline mode cannot answer requests nobody recorded. This is stated in the README and
  shown in the UI.
- Bad: the A6 ablation may show that the loop adds little over single-step edits. That is
  still a reportable finding, but a weaker story for the agent track.
- Bad: plan versions last only for the session. Revisiting a plan later means starting from
  the updated note.

### Next step

Write the demo conversation as a script of 6–8 turns before writing code, and derive the
final action set from it. If possible, ask a practising dietitian what is missing.

### Revisit when

Revisit this decision if:

- the demo script or a dietitian's review shows the action set misses common requests;
- A6 shows no benefit from the loop on the dev conversations; or
- M3′ runs late, in which case the conversation shrinks to buttons plus `explain`, and the
  agent loop moves to M4′.
