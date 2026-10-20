<!--
SPDX-FileCopyrightText: 2026 Longho Bernard
SPDX-License-Identifier: CC-BY-4.0
-->

# ADR-041: Grounded plan explanations

- Status: Accepted
- Date: 2026-10-20
- Refines: the implementation plan's §5.8 (grounded explanation) and ADR-001 (the LLM never
  selects recipes or decides safety)

## Context and problem statement

The plan calls for an explanation of each plan that cites its facts. A post-check confirms
each cited id exists and every number appears in the context, and drops unsupported
sentences. That leaves several questions open:

- when the explanation runs;
- what the facts are;
- whether the post-check is enough;
- whether the agent's answers ("why this recipe?") are held to the same standard.

## Decision outcome

- **On demand, not on every plan.** The Explanation tab runs it for the current version, and
  `service.explain(session_id)` keeps the result on that version. Planning gains no model call
  and no latency, and a failed or unrecorded call never fails a plan. Only an `ok` result may
  carry an explanation; `PlanResult` enforces this.
- **The facts are retrieved from the checked plan, never searched for.** Code builds every
  fact. Each has an id:
  - P1: the profile;
  - P2: how many recipes match the client's preferences;
  - M1…: each planned recipe, with its meals, nutrition per serving, ingredients and tags;
  - N1–N4: energy against its target and tolerance, energy by day, the spread, and repair
    rounds;
  - S1: the final safety re-check;
  - X0…: the number of rejected recipes, and the most varied reasons with their knowledge-graph
    paths.

  Angle brackets are removed from the facts, so note text cannot close the `<facts>` tag.
- **The post-check drops a sentence when:**
  - it cites no fact;
  - it cites an id it was not given;
  - it cites more than `explain.max_citations` (3) facts;
  - it states a number that its cited facts do not contain;
  - it comes after `explain.max_sentences` (8) sentences.

  Dropped sentences are kept with their reason, so groundedness can be measured.
- **Code makes the comparisons, and the model only words them.** In the first version, every
  sentence passed the check, yet the model wrote "all above the 1620 kcal target" when one day
  was 1468. Every number it used was present in the facts; the comparison was its own. The
  facts now carry each comparison the verifier made:
  - the percentage off target, and whether that is inside the tolerance;
  - the lowest and highest day;
  - the safety verdict;
  - the rejection count.

  The prompt asks the model to restate its cited facts and add no claim of its own. A sentence
  that needs many facts is a summary nobody checked, which is why the citation cap exists.
- **The agent's answers get the number check.** After an `explain` action, a reply sentence
  that states a number not found in the request or in the turn's tool results is dropped. A
  note in the reply says so.
- **Offline mode replays recorded explanations** of the demo scenarios' first plans
  (`nox -s record -- explanations`). Any other plan offline says that live mode is needed.
- **The API is unchanged.** It exposes plans, not revision sessions, so `explanation` stays
  null there.

### What reading the recorded explanations showed

| | Sentences kept | Sentences dropped | Kept but overreaching, on my reading |
|---|---|---|---|
| First version | 24 | 0 | at least 5 |
| With code-made comparisons and the citation cap | 23 | 1 | 3 |

The three still overreaching:

- "with no allergies, excluded foods or preferences", although the client excludes spinach;
- "mainly because they contained spinach", generalising from the listed reasons;
- the same "mainly" claim for milk.

A number check catches invented numbers, not wrong claims built from true ones, so
claim-level groundedness must still be labelled by hand (§5.8's metric).

### Consequences

- Good: no sentence reaches the dietitian without a citation they can open, and no number
  appears that the plan does not contain.
- Good: the explanation cannot change a plan or a safety decision. It reads a finished result.
- Bad: a true sentence can be dropped, for example one that rounds a number or needs four
  facts.
- Bad: groundedness above the number level depends on the prompt and the model. The metric is
  manual, on 30 plans, and is reported with the model's name.

### Revisit when

The manual groundedness labels are in, the configured model changes, or the API gains
session endpoints.
