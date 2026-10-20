<!--
SPDX-FileCopyrightText: 2026 Longho Bernard
SPDX-License-Identifier: CC-BY-4.0
-->

# ADR-046: The evaluation harness, the A0 baseline and the simulated reviewer

- Status: Accepted
- Date: 2026-10-20
- Implements: build step 11 (IMPLEMENTATION_PLAN.md §5.9, §9); refines ADR-024

## Context and problem statement

Step 11 needs an evaluation harness that runs a configuration over a split and reports it
with a manifest, the single-prompt baseline A0, and the simulated reviewer for the scripted
conversations. The plan left open where the code lives, how a baseline that writes free-form
meals is scored with the same tools, what counts as success, and how the test split is kept
to one run per configuration.

## Decision outcome

**Layout.** The harness is a package, `nutricart.evaluation`, run with
`nox -s eval -- run --config config/ablations/A1.yaml --split dev` and `nox -s eval -- report`.
The plan's `eval/run.py` would sit outside the installed package and outside the type check.
Each run writes `results.jsonl`, `conversations.jsonl`, `metrics.json`, `run_manifest.json`
and `summary.md` to `eval/runs/<run id>/` (gitignored). `report` copies the newest run of each
configuration's manifest and metrics to `eval/reports/runs/` and writes
`eval/reports/summary.md`, so every reported number has its manifest beside it.

**Ablations.** An ablation file holds overrides only and is named after its ablation:
`A0.yaml` sets `eval.system: single_prompt`; `A1.yaml` restates the default. Settings gain
`eval` (system, library, attempts, conversations, reviewer budget, git timeout) and
`baseline` (its output budget).

**The A0 baseline.** One call, no tools, no re-prompt. The note goes in as delimited data,
exactly as the parser sends it, and the reply must validate against `BaselinePlan`: meals
with ingredients in whole grams for one person, a list in whole grams for the household, or
a question. Grams avoid unit conversion when scoring. A reply that does not validate is an
error outcome, not a crash.

**Scoring, the same for both systems** (`evaluation/scoring.py`):

- Every plan is judged against the **gold profile**, never the system's own reading of the
  note, so a parser that misses an allergy shows up as an unsafe plan.
- **Safety** uses the knowledge-graph checker. A food the graph does not know makes a plan
  *unverifiable*, reported apart from *unsafe*; both fail.
- **Nutrition** uses the verifier against the gold targets. When the nutrient table lacks a
  food, nutrition is *unscored* and the plan fails; the count is reported.
- **Completeness:** every requested meal is planned, and the list covers every food of the
  week except those no list buys (`shopping.not_bought`).
- **Task success:** for a note whose gold says to ask, a question; otherwise a plan that is
  safe, verifiable, within tolerance and complete.
- **Parser:** micro-averaged precision, recall and F1 over profile facts, per field and
  overall.
- **Cost and latency** come from each run's trace. pass^k is the share of notes whose every
  attempt succeeded.

**The simulated reviewer** (`evaluation/reviewer.py`). The script's turns run as the
recorder sent them, so offline mode replays them. The reviewer then rejects, with the swap
button, the earliest meal containing a hidden dislike (by the graph's closure). It accepts
NutriCart's pattern question when its food covers a dislike, and approves once no dislike is
left, within `eval.reviewer_max_actions`. Grading uses only the final state: each gold field
is a named check. Ask-or-act and scope accuracy compare each message turn's response with the
script. An unconfirmed loosening is any restriction the final profile dropped without a
confirmation click. A conversation whose replies are not recorded is counted as not
recorded, never as a failure or a success.

**Integrity.** The test split runs whole (`--only` is refused). A second test run of the
same ablation, library and model is refused while the first one's manifest exists. The
manifest records the commit and whether the tree was dirty, the SHA-256 of each config file
and prompt set, a digest of every resolved setting except secrets, the mode, model, seed and
note ids. The archive library is refused until it can be planned (step 10's vectors and
nutrient table).

### Consequences

- Good: A0 and A1 differ only in the system. Safety, nutrition and completeness come from the
  same functions and the same gold.
- Good: a misparse is counted where it matters, in the plan's safety, not only in the parser
  F1.
- Bad: A0 fails a plan whose foods the nutrient table lacks, although a person could score
  it. The unscored count is reported so the reader can see how often that happened.
- Bad: asking A0 for grams makes its task a little easier than free text. It is still one
  prompt with no tools.

### Revisit when

The archive library can be planned, the nutrient table covers more foods, or step 12 adds the
fault runs and the failure taxonomy.
