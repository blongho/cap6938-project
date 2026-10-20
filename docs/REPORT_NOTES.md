# Notes for the final report

> **Notes.** These are findings to cite in the final report, each dated and with its
> evidence. They record what was observed. Decisions are in the [ADR log](adr/README.md) and
> build status is in [`STATUS.md`](STATUS.md). Add an entry when a finding comes up, rather
> than reconstructing it at writing time.

## RecipeNLG could not serve as a reproducible evaluation corpus

- Observed: 2026-10-19
- Decision: [ADR-023](adr/023-archive-evaluation-library.md)
- Report section: data, and limitations

RecipeNLG (Bień et al., INLG 2020) is the established modern recipe corpus. Two problems
rule it out for an evaluation that others must be able to reproduce.

**License.** Its terms allow non-commercial research and teaching use only. Access is
granted on request, and the data may be shared only with people who accept the same terms.
The project's evaluation replays from committed recipes, vectors and recorded model replies,
and none of those may contain RecipeNLG text. Others would have to obtain the data
themselves, and the exact replay would break.

**Distribution.** As of 2026-10-19, at <https://github.com/Glorf/recipenlg/issues>:

| Issue | Opened | What it reports | Answered |
|---|---|---|---|
| [#8](https://github.com/Glorf/recipenlg/issues/8) | 2026-09-21 | The dataset download at <https://recipenlg.cs.put.poznan.pl> has returned "Internal Server Error" for several weeks. The authors of an EMNLP 2026 paper (arXiv 2609.01246) say their readers cannot rebuild the RecipeNLG subset that paper evaluated on. | No |
| [#6](https://github.com/Glorf/recipenlg/issues/6) | 2022-06-22 | There is no official train/validation/test split. It is unclear whether Recipe1M's validation and test recipes leak into RecipeNLG. | No |
| [#7](https://github.com/Glorf/recipenlg/issues/7) | 2025-03-01 | The published NER model does not load in current spaCy. | No |

The repository's last push was on 2022-03-07. The landing page loaded on 2026-10-19, but
the download sits behind a license form that was not submitted. The error in #8 was
therefore not reproduced first-hand. The report should cite the issue rather than claim the
outage was observed.

**Point for the report.** A corpus that is restricted and whose availability depends on a
single university server cannot carry results that others are meant to reproduce. #8 is a
published example of that failure. The project therefore evaluates on two libraries:

- its own project-written recipes;
- a pinned import from open-recipe-archive (Unlicense, public-domain cookbooks).

The trade-off belongs in the limitations section: archive results are historical recipes
and cannot be compared with results published on RecipeNLG.

**Before submission.** Re-check the three issues and the download, and update the dates
above. Confirm the arXiv number and title of the paper cited in #8 before citing it
directly.

## The instructor's "just prompting" caution, and how the project answers it

- Observed: the comment came with the proposal feedback. It is recorded here on 2026-10-19.
- Decisions: [ADR-001](IMPLEMENTATION_PLAN.md#11-decisions-recorded),
  [ADR-024](adr/024-conversational-revision-agent.md)
- Report section: introduction, design, evaluation and discussion

**The comment, verbatim:** *"A word of caution is that if it is just prompting a LLM in the
end, this may get a lower score."*

**The grading criteria (Agent Track):**

| Criterion | Weight |
|---|---|
| Difficulty level | 30% |
| Code runnability | 30% |
| Presentation, demo and usable system | 20% |
| Uses course learning | 20% |

**The answer has two parts.** The report should present them together.

1. **The LLM does not decide (ADR-001).** Retrieval, knowledge-graph reasoning, reranking,
   entity linking and verification choose the recipes and enforce safety. The LLM reads the
   note and phrases text.
2. **The LLM still has an agent's job (ADR-024).** It chooses typed actions over those tools
   while the dietitian revises the plan, and it reacts to the tools' results. Safety stays
   symbolic: tightening applies at once, and loosening waits for the dietitian's
   confirmation.

Part 1 alone invites the opposite objection, that a fixed pipeline is a workflow rather
than an agent. Part 2 answers that objection without giving the LLM a safety decision.

**Evidence to put in front of the reader.** Name each piece as the answer to the comment.

- **Scenario 2:** the single-prompt baseline (A0) puts whey in a milk-allergic client's
  plan, and NutriCart rejects it with the knowledge-graph path. This is the opening of the
  presentation, not one row in a table.
- **The A0 vs A1 table:** violation rate, nutrition within tolerance, list completeness.
- **The A6 row:** the agent loop against single-step edits. If the loop adds little, report
  that honestly.
- **The asymmetric-safety invariant:** zero loosening without confirmation across every
  test conversation, together with the Hypothesis property over random action sequences.

**Runnability (30%).** The fresh-clone, no-key demo and the exact replay of the evaluation
tables answer this criterion. The report should show the command and the run manifest.

**Course topics.** Present the honest mapping, including the gaps. The project plan's §3
holds the full table.

| Topic | Where it does work |
|---|---|
| Dense representation | Recipe embeddings; ingredient-to-FDC entity linking |
| KG learning (KGE, GNN) | **Not used.** The KG is hand-curated for correctness (ADR-002). Learned ranking of substitution candidates was considered and parked. |
| Symbolic and neuro-symbolic | The KG reasoner gates every plan; the LLM's reading is mapped through the KG (ADR-020) |
| Retrieval and re-ranking | Dense retrieval, cross-encoder reranking, MMR |
| RAG | Explanations and "why this recipe?" answers, with citations checked |
| Recommendation | Constrained recommendation with diversity; relevance feedback from rejections (A7) |
| AI agents | The revision agent; the bounded repair loop; fault recovery |
| Knowledge editing | **Not used.** A cheap experiment, a KG edit compared with an in-context edit to the A0 baseline, is parked for M3′ if time allows. |

**Before submission.** Check the topic names against the course slides, so the report uses
the course's own terms.

## FoodData Central keyword search misses plain staples, which caps a naive linker

- Observed: 2026-10-19, building the nutrient table
- Decision: [ADR-025](adr/025-committed-nutrient-table.md)
- Report section: entity linking (dense knowledge representation), and evaluation

The naive linker matches FDC search hits by words. Its choice stood for **115 of 174
ingredients (66%)**. The other 59 needed a reviewed override, recorded with a reason in
`data/nutrition/overrides.yaml`.

**The main cause is retrieval, not scoring.** For one-word staples, FDC's keyword search
(`/foods/search`, SR Legacy and Foundation) does not return the plain food in its top 25
hits:

- "Milk" returns milk crackers, frozen milk desserts, a protein powder and sheep milk, but
  not "Milk, whole, 3.25% milkfat".
- "Rice" returns rice cakes and rice flour.
- "Oats" returns oat bran products.

Given only near misses, word scoring picks a plausible but wrong food: sheep milk, pork
backfat for pork (812 kcal per 100 g), wild rice, oat bran, sour cream for cream. Most of
these pass a name check and would distort nutrition without a review.

**Point for the report.** This motivates the hybrid linker (dense retrieval over a local FDC
index, plus lexical and data-type features). It also gives a measured baseline: accuracy@1
of the naive linker against the reviewed links, to compare with the hybrid linker on the
gold set.

**Caveat.** The 115 accepted links were reviewed by name only, not one by one against
alternatives. The gold set in build step 8 should re-check a sample of them.

## A store's terms shape the evaluation, and the safety rule shows up in the numbers

Three findings from build step 7 (2026-10-19) belong in the report.

**Kroger's terms forbid recording its responses (ADR-022), so offline mode matches against
invented products.** `data/commerce/products.yaml` holds a "Demo Market" product for each of
the 173 ingredients the library buys, plus wrong-form distractors such as garlic powder. The
product-match rate offline therefore measures the matcher on invented descriptions, not
Kroger's. The real rate comes only from the live audit (n = 30, build step 13), and its raw
responses are deleted after the audit. The report should present the offline figure as a
check of the matcher's logic, not of its accuracy.

**Fail-closed status is visible in the results.** Before the repair loop exists, any week
outside tolerance is `infeasible` (ADR-030). Of the 10 dev notes:

- 6 end `ok`;
- 2 end `needs_clarification`: an ambiguous "nuts", and the unrecognised allergy "kiwi";
- 2 end `infeasible`: protein 32% short of the target in one, one day 20% under on energy in
  the other.

This baseline is what the step 9 repair loop and reranker are measured against (repair
success rate). It also shows the system refusing instead of shipping near misses.

**A demo framework can call third parties unasked.** Streamlit sends usage statistics by
default, and at startup it asks `checkip.amazonaws.com` for the machine's public address. Both
are switched off in the launcher (ADR-029). This is worth a sentence in the
reproducibility and privacy discussion: "offline" had to be checked, not assumed.

## The benchmark: what annotating it showed, and what must be disclosed

Findings from build step 8 (2026-10-19). The files are described in
`data/benchmark/DATA_CARD.md`.

**Disclose AI assistance.** The notes and every gold annotation were drafted with an AI
coding assistant under the author's direction, and the author's review is pending. The report
must say so, and state how many items the author checked: for example, "a sample of n notes,
links and conversations was checked by the author; m corrections were made". No dietitian
annotated the data, so there is no inter-annotator agreement to report.

**Half the clear notes cannot be planned yet.** Of the 109 notes with a clear profile, only
52 end `ok` when their gold profile is planned. Most of the others are infeasible because of
a single-meal day: with dinners only, the 2-serving cap on a light recipe cannot reach the
day's energy target, and there is no other meal that day to make up the difference (ADR-030).
This is the baseline that the step 9 repair loop, which swaps in denser recipes, is measured
against.

**The naive linker's errors are real but few.** Against the gold links, the committed table
is right for 171 of 174 library ingredients. The naive linker chose 115 of them, and 112 of
those are right. All three errors are about the form of the food, the case the hybrid linker
must handle:

- fresh coconut meat for dried shredded coconut, which has about twice the energy;
- buckwheat groats for buckwheat flour;
- whole-seed sesame butter for tahini.

The table still holds the three wrong foods. Each needs a reviewed override, and the coconut
one changes recipe energy.

**Preferences are judged, but the pipeline ignores them.** Thirty notes state a cuisine or
style preference, and relevance is graded on it. NutriCart's profile has no preference field
yet, and retrieval queries depend only on diet and meal slot. Recall@20 and nDCG@10 will
therefore show how much ranking ignores what the note asks for. This is a measured motivation
for carrying preferences into the reranker in step 9.

**The scripts settled the agent's action set.** Writing 30 conversations exposed two
requests the starting set could not express: skipping a meal, and moving to a stricter diet.
ADR-031 adds `skip_meal` and a tighten-only `set_diet`. A looser diet still goes through
`relax` and the dietitian's confirmation.

## Ranking, repair and the revision agent: what building step 9 showed

- Observed: 2026-10-19
- Decisions: [ADR-032](adr/032-preferences-and-precomputed-reranker.md),
  [ADR-033](adr/033-conflict-detection-and-repair.md),
  [ADR-034](adr/034-revision-agent-runtime.md)
- Report sections: method, results (dev only), limitations

All numbers here are on the dev split, which is the only split used for tuning. The step 8
baseline of "52 of 109 clear notes plan `ok`" included test notes; it should not be cited
alongside these. Test results come once per configuration in build step 12.

**Ranking on the 10 dev relevance notes** (gold profiles as input, so parsing errors do not
count):

| Ranking | nDCG@10 | Recall@20 (grade ≥ 2) |
|---|---|---|
| Dense order (ablation A3) | 0.633 | 0.621 |
| Nutrient fit alone | 0.457 | 0.558 |
| Preference match alone | 0.886 | 0.727 |
| Cross-encoder alone | 0.888 | 0.729 |
| Equal weights | 0.896 | 0.700 |
| Tuned: dense 0.3, cross-encoder 0.3, nutrient fit 0.1, preference 0.3 | **0.913** | 0.725 |

The weights come from a 0.1-step grid on 10 notes, so they may overfit. Preference match
scores well partly by construction (see the data card's relevance section).

**Planning outcomes on the 40 dev notes:**

| Status | Before step 9 | After step 9 |
|---|---|---|
| `ok` | 18 | 32 |
| `infeasible` | 15 | 1 |
| `needs_clarification` | 7 | 7 |

- **Most of the gain is repair.** The worst failure before was a dinner-only day too light
  even at two servings.
- **The one remaining failure** is dev-003, a vegan, sesame-free 1,600 kcal week that stays
  21% short of a 20% protein target. This is a real limit of the library.
- **Weights affect feasibility too.** With equal rerank weights dev-025, a macro-split note,
  planned `ok`, but with the tuned weights it did not. It did once repair could make several
  macronutrient swaps per round.

**A new schema field disturbed unrelated fields.**

- **What happened.** Adding `likes` to the intake schema changed the recorded model's
  answers elsewhere, at temperature 0:
  - it split "tree nut allergy (cashew, walnut)" into two foods;
  - it listed an allergy under foods to avoid as well;
  - it wrote "Ketogenic diet" with the word "diet".
- **The effect.** Exact parses fell from 38 to 31 of 40.
- **The recovery.** Prompt rules and deterministic builder fixes brought it to 39 of 40.
  Only dev-037 remains, the drug and latex allergies.
- **Point for the report:** structured output is not stable under schema changes. Every
  change to the schema has to be measured again, and keeping parse fixes in deterministic
  code makes them robust to it.

**The live agent's first run of the demo script (cv-001) exposed three design problems,
before anything was recorded:**

- **"Make Tuesday lighter" changed nothing.**
  - **Why.** A 15% shift left the dinner within the 10% tolerance of its new target, at
    the same portion.
  - **The fix.** The step is now 25%. Above 23%, the old energy always leaves the new
    tolerance band.
- **"Spread the difference" changed nothing either.**
  - **Why.** A 4% spread per meal is smaller than a quarter-serving step.
  - **The fix.** Balancing now moves whole steps onto the meals with the most room.
- **The model asked again after a `relax`, and repeated it.** A prompt rule and a guard
  against repeated actions fixed this.
- **The recorded run.** It met every gold predicate the agent can see: salmon excluded,
  Tuesday lighter, Wednesday kept, peanut pending. Only the hidden mushroom dislike, which
  needs the simulated reviewer, was not tested.
- **The cost.** Recording took 13 requests in 5 minutes at the free plan's pace.
- **Point for the report:** the agent loop surfaced numeric problems that a single-step
  design would have hidden. The model read the week's energy in the results, saw it now ran
  4% low, and asked about it.

**Wording still slips without a groundedness check.** In the recorded run the agent said
"the peanut allergy has been relaxed and is pending confirmation". The facts were right,
but the first clause overstates. Step 10's claim check addresses this.

**Free-plan limits shape what is recorded.**

- **The size.** An agent step sends about 2,500 tokens, and Groq's free plan allows about
  8,000 a minute.
- **The consequence.** Recording all 30 conversations would take hours and several hundred
  thousand tokens. Only `cv-001` is recorded now.
- **Plan for the evaluation.** The other dev conversations are recorded with the simulated
  reviewer in build step 11, and test conversations once, at evaluation time.

## Old cookbooks rarely list amounts: what the archive import showed

- Decision: [ADR-039](adr/039-archive-import-details.md); counts in
  `data/recipes/archive/DATA_CARD.md`.

The first import read 19,491 recipes from the 12 English collections and kept 48. Three
recipes in four dropped because an ingredient line had no amount: nineteenth-century books
list "butter" and "flour", and give the amounts in the method. The finding matters for the
report in two ways:

- **It explains the archive's size.** A small archive is a property of the source and of a
  strict, published rule, not of choices made by hand. The drop table belongs next to every
  archive result.
- **Safety shapes the parser too.** A name may lose leading words only if none of them is an
  ingredient, or an ingredient made into an adjective: "anchovy cream" stays unknown rather
  than becoming cream, which would hide a fish allergen, and "buttered toast" stays unknown
  rather than becoming bread. This costs recipes and is the same fail-closed rule as the rest
  of the system.

If the method is used for amounts (open in ADR-039), report how often the amount found was
checked as right on a sample, alongside the recipes it added.

Knowledge graph v2 (ADR-040) nearly doubled the recipes whose every name is known, from 1,430
to 2,821, yet the archive kept only one more recipe: most of the newly readable recipes have
no meal-type rule or cannot be weighed by the nutrient table. Growing the graph and rebuilding
the nutrient table are one piece of work, as far as the archive is concerned.

## A number check is not a groundedness check: what the explanation showed

- Decision: [ADR-041](adr/041-grounded-plan-explanations.md).

The plan's post-check (every cited id exists, every number appears in the context) passed
all 24 sentences of the first three recorded explanations. Reading them showed at least five
wrong claims. The worst was "daily totals range from 1468 to 1716 kcal, all above the 1620
kcal target": every number was real, and the comparison was the model's own.

- **Give the model the comparisons, not the numbers alone.** Once code stated each comparison
  the verifier makes (percentage off target, inside the tolerance or not, lowest and highest
  day, the safety verdict, the rejection count), and a sentence could cite at most three facts,
  the same plans gave 23 kept sentences, one dropped, and three that still overreach on my
  reading. Two of the three say "mainly", generalising from a few listed rejection reasons.
- **What to report.** Report the automatic check's drop counts beside the manual claim-level
  labels, never instead of them. The check guarantees that no number is invented. Only the
  labels measure whether a claim is true.
- **The same lesson as the planner.** Wherever a claim can be computed, code computes it and
  the language model only words it. This is ADR-001's split, applied to explanations.

## Reading amounts from the method: accuracy before yield

- Decision: [ADR-043](adr/043-amounts-from-the-method.md).

A loose first version took 12,481 amounts from methods and let 3,614 recipes past rules 1 and
2, but only 13 of 30 sampled amounts were right. Typical errors were ratios ("a pint of wine to
each pint"), parts of a food ("the yolks of two eggs" read as two eggs) and vague amounts ("a
little sugar"). After four rounds of tightening, a held-out sample scored 28 of 30, but only
42 more recipes pass rules 1 and 2. Report both numbers: the precision of the rule, and how
little it adds while the nutrient table cannot weigh archive ingredients.
