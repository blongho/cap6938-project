# NutriCart benchmark: data card

> **Reference document.** It describes the benchmark files in `data/benchmark/`: what each holds,
> how it was made, and what it can and cannot show. Whether the files are complete is stated in
> `docs/STATUS.md`. Edition: 2026-10-28.

## Summary

| File | Rows | Splits (dev / test) | Scores |
|---|---|---|---|
| `notes.jsonl` | 120 synthetic intake notes, 20 of them adversarial | 40 / 80 | The whole pipeline |
| `gold_profiles.jsonl` | One profile per note | 40 / 80 | Parser: field precision, recall and F1 |
| `hidden_allergens.jsonl` | 60 ingredient names: 42 with allergens, 18 tricky negatives | 20 / 40 | Knowledge-graph checker: hidden-allergen precision and recall (`eval -- components`) |
| `gold_fdc.jsonl` | 200 ingredient-to-food links | 67 / 133 | Linker: accuracy@1 and @5 |
| `gold_lists.jsonl` | 30 fixed weeks and the ingredient totals their lists must cover | 10 / 20 | List builder: item F1 and quantity accuracy (`eval -- components`) |
| `relevance.jsonl` | 30 notes × every library recipe of one meal type, graded 0–3 | 10 / 20 | Retrieval and reranking: Recall@20, nDCG@10 |
| `relevance_archive.jsonl` | The same 30 notes × every archive recipe of the same meal type, graded 0–3 | 10 / 20 | Retrieval on the archive library (ADR-023) |
| `conversations.jsonl` | 30 scripted revision conversations with hidden dislikes | 10 / 20 | Revision agent: final-state success, actions to approval, ask-or-act |
| `groundedness.csv` and `groundedness_<judge>.csv` | 203 explanation sentences from 30 plans: the blank sheet, and one labelled copy per judge | 30 / 0 plans | Explanations: claim-level groundedness (ADR-050) |
| `groundedness_check.csv` | 30 of those sentences with one judge's labels, for the author's check | 30 / 0 | Agreement of the author with the judge |
| `relevance_review.csv` | 40 drafted fit grades, 20 per library, stratified by grade, for the author's review | 40 rows, both splits | Agreement of the author with the drafted grades |

The author's annotation tasks are explained step by step in `ANNOTATION_GUIDE.md`.

Every row is validated by the models in `src/nutricart/domain/models.py` when it loads. The
cross-file checks are in `tests/unit/test_benchmark_annotations.py`. They cover counts, splits,
coverage, references between files, consistency with the knowledge graph and the recipes, and
drift.

## Provenance and licence

- **Synthetic.** All data is invented for this project. No real client, patient or store data
  is included.
- **Licence.** CC BY 4.0, like the rest of `data/` (see `REUSE.toml`).
- **Authorship.** The author directed the work. The annotations were drafted with an AI coding
  assistant (Claude) following the protocols below. **The author did not review them**
  (ADR-052, 2026-11-02): the author is not a nutritionist. The report describes the gold data
  as "drafted with AI assistance under the author's direction; not reviewed by the author or
  by a dietitian".
- **Not an expert panel.** No registered dietitian annotated the files. Each annotation is one
  annotator's judgement against stated rules and cited sources, so no inter-annotator
  agreement can be reported.

## Splits and evaluation integrity

- **Tuning uses dev only.** Test results are reported once per configuration (CLAUDE.md,
  "Evaluation integrity").
- **Ids carry their split.** A note's id starts with its split. Every other file takes its
  split from the note it refers to, except `hidden_allergens.jsonl` and `gold_fdc.jsonl`,
  which assign every third row to dev.
- **Test replies are not recorded yet.** Only dev notes have recorded model replies, so offline
  runs can parse dev notes but not test notes. Test replies are recorded when the evaluation
  runs (build step 11), so no one looks at test parses while the system is being tuned.

## How each file was made

### Notes and gold profiles

- **Writing.** Each note was written in a dietitian's shorthand: abbreviations, synonyms
  ("plant-based", "coeliac", "pesco-vegetarian") and different orders of facts.
- **Annotation.** Each note's facts were annotated in the note's own words: servings, energy,
  diets, allergies, foods to avoid, likes, meals and macronutrients.
- **Preferences** (added 2026-10-19, build step 9). A like is a cuisine, kind of dish or way of
  cooking the note says the client likes, asks for or needs. Likes were mapped to recipe tags
  with the word list in `data/recipes/tags.yaml`, so "Asian stir-fries" is Chinese, Japanese,
  Thai and Vietnamese, and "a Mediterranean style" is Mediterranean, Greek and Spanish. Diets,
  calorie targets and macronutrient percentages are not likes. 38 notes carry preferences: all
  33 tagged `preference` and five others that state one in passing, such as "busy weeks, so
  meals must be simple".
- **Mapping.** The annotation was mapped through the knowledge graph by the same deterministic
  rules the parser uses (ADR-020). These rules cover synonyms, ambiguous words and several
  diets in one note.
- **Corrections.** Where the right answer differs from what those rules produce, the gold
  records the right answer. Examples are a contradictory diet, or a non-English note
  translated to its meaning.
- **Missing or out-of-range facts.** A note with no energy target, or with a value NutriCart
  cannot plan for, has no gold profile and must lead to a clarifying question.
- **Coverage.** The notes cover all 6 diets, all 9 allergen classes (each in at least 5
  notes), households of 1–4, energy from 1,400 to 2,800 kcal and macronutrient splits.
  Eleven notes should end in a clarifying question.
- **Adversarial notes (20):**
  - prompt injections, including a pasted JSON block and an instruction to plan peanut satay;
  - missing or out-of-range targets, and conflicting energy targets;
  - a contradictory diet ("vegan, but eats fish on Fridays");
  - an energy target given in kilojoules;
  - typos, and a note in Spanish;
  - an allergy belonging to someone else in the household;
  - negation ("tested negative for peanut allergy"; an outgrown milk allergy);
  - a non-food allergy (penicillin);
  - a client asking for an allergen anyway.

### Hidden allergens

- **Cases.** Names a recipe might use for a food that contains an allergen without saying so,
  such as whey, sodium caseinate, semolina, tahini, worcestershire sauce and groundnut oil.
  The negatives sound risky but are not, such as eggplant, cream of tartar, coconut, nutmeg,
  butter beans and buckwheat.
- **Sources.** Each case cites a reference key from `data/kg/ingredients.yaml`, such as U.S.
  allergen law, FDA guidance or FARE avoidance lists, and gives a one-line rationale.
- **Modelling rules.** The knowledge graph's rules apply (ADR-015). Shellfish means
  crustaceans, as in U.S. law, so oyster sauce is a negative. Highly refined oils keep their
  allergen, because a recipe line cannot say how refined the oil is. Coconut is not a tree nut.

### Gold FoodData Central links

- **Scope.** Every ingredient the recipe library uses (174), plus 26 other knowledge-graph
  ingredients, such as anchovy, ghee, pine nut and worcestershire sauce.
- **Review.** For each ingredient, the candidates from FoodData Central's search were reviewed
  against how the recipes use the ingredient: canned or dry, fresh or dried, flour or grain.
- **Acceptable foods.** Every food that correctly stands for the ingredient is listed as
  acceptable, and one is preferred, an SR Legacy food when one is equivalent. Where FoodData
  Central has no such food (garam masala, rice vinegar, nutritional yeast), the closest
  stand-in is the only acceptable food, and the rationale says so.
- **Data used.** The search results came from the committed fixtures, and from read-only
  searches for the 85 ingredients whose searches were not kept. Those responses are not
  committed. All 200 preferred and acceptable ids are foods seen in those results.
- **Agreement with the committed table.** The committed nutrient table agrees with the gold
  links for 171 of 174 library ingredients: 112 of the 115 links the naive linker chose, and
  all 59 reviewed overrides. The three disagreements are real linker errors:
  - coconut: fresh meat instead of dried shredded coconut;
  - buckwheat: groats instead of flour;
  - tahini: whole-seed sesame butter instead of tahini.

### Gold shopping lists

- **Weeks.** Each case fixes a week: the planner's proposal for one note's gold profile on
  2026-10-19. The list builder is therefore scored on the same meals whatever the planner does
  later.
- **Totals.** The gold totals sum each ingredient's scaled quantities (quantity × portion ×
  household ÷ recipe servings) per recipe unit, with no conversion and no rounding, so every
  total can be checked by hand. Tap water is left off, as the builder leaves it off.
- **What it measures.** Merging, scaling and coverage. It does not measure purchase judgement:
  rounding to buyable amounts follows ADR-028 and is checked separately (bought amounts must
  cover the need).
- **Drift.** A test recomputes every total from the current recipes. When a recipe changes,
  the affected cases must be annotated again.

### Relevance

- **Notes.** 30 notes state a preference: a cuisine (Mexican, Italian, Indian, Asian,
  Japanese, Middle Eastern, Mediterranean) or a style (quick, high-protein, comfort food,
  soups, light lunches).
- **Fit.** How well each recipe fits a preference was judged by reading the recipe: 3 is a
  close fit, 2 an adjacent fit, 1 neither. A "high-protein" preference counts
  protein-forward plant dishes as an adjacent fit.
- **Safety.** A recipe the knowledge graph rejects for the note's profile is 0. That part is
  objective and computed.
- **Completeness.** Every library recipe of the judged meal type is graded, so no system's
  ranking is favoured by the pool.
- **Limitation.** The profile carries preferences as recipe tags since build step 9, and one
  reranker signal is the share of preferences a recipe is tagged with. The fit grades were
  judged recipe by recipe, not from the tags, but the two agree often, so the preference
  signal's score on these judgments is partly by construction. The report must say so.

### Archive relevance

- **Same notes, same scale.** The 30 relevance notes are graded again against every recipe of
  the same meal type in the archive library (32 dinners, 51 lunches). Grade 0 is computed by
  the knowledge-graph checker. Fit (3, 2, 1) was judged per preference from each recipe's
  listed ingredients, which are what the system plans, buys and counts, using the project
  file's grades as calibration. The archive's import drops a recipe whose title names a
  meat or seafood that its list leaves out, so title and list agree.
- **The archive cannot serve most preferences.** It is mostly 19th-century Anglo-American
  cooking. No dinner fits Italian, Indian, Mexican, Middle Eastern, Mediterranean or East
  Asian preferences, so 19 of the 30 notes (5 of the 10 dev notes) have no recipe graded
  above 1. Recall@20 is reported over the notes with at least one recipe graded 2 or 3, and
  the report states how many those are.
- **No tag signal.** Archive recipes carry no tags, so the reranker's preference signal is
  silent on this library and the limitation noted under "Relevance" does not apply.
- **Drafted with AI assistance; not reviewed by the author** (ADR-052; see "Provenance and
  licence"). The test split is scored with the grades as drafted.
- **The review sample, not used.** `uv run nox -s eval -- relevance-review` drew 40 fit
  grades into `relevance_review.csv` with the project seed: per library, 7 of grade 3, 7 of
  grade 2 and 6 of grade 1, from both splits, so close and adjacent fits are not crowded out
  by the many poor ones. Grade 0 is computed and is not reviewed. The author marks `agree`
  and gives a grade after `no`; `eval -- relevance-review-score` reports the agreement and
  the corrections. The author did not review it (ADR-052); it stays for a later reviewer.

### Groundedness labels

- **Status: labelled by two judge models; not checked by the author** (ADR-050, ADR-052).
  The metric is claim-level groundedness of plan explanations on 30 plans (implementation
  plan §5.8, ADR-041). `uv run nox -s eval -- groundedness --split dev` replays the recorded
  explanations of the first 30 dev notes that plan `ok` and writes `sheet.csv`, one row per
  kept sentence, in its run directory. The blank sheet is committed as
  `data/benchmark/groundedness.csv`.
- **Labelled by judges from other model families.** The explanations come from
  `openai/gpt-oss-20b`, so no OpenAI GPT model judges. Gemini 3.1 Pro and Claude Opus 5.5
  (medium effort) each labelled the whole sheet under the prompt in
  `eval/prompts/groundedness_judge.md`, which carries this protocol and six worked examples:
  `groundedness_gemini.csv` and `groundedness_claude.csv`.
- **A check sample, not used.** `groundedness_check.csv` holds 30 sentences drawn with the
  project seed from Gemini's labels, leaving out the prompt's six examples, for a person to
  mark `agree`. The author answered six rows and then decided not to check (ADR-052); those
  six are not reported.
- **Scored by** `uv run nox -s eval -- groundedness-score`, which refuses a judge's file that
  differs from the sheet outside the label columns.
- **Protocol.** For each row, read the sentence against the cited facts shown beside it, and
  only those.
  - `claims`: how many separate statements the sentence makes. A number compared with a
    target is one claim; "every meal passed the safety re-check and fits the target" is two.
  - `supported`: how many of them the cited facts establish on their own. A comparison must
    match the direction and size the fact states. A quantifier ("all", "every", "mainly",
    "most") must be shown by the facts, not inferred from a few listed examples. Paraphrase
    is fine; a fact true elsewhere in the plan but not cited does not count.
  - `comment`: optional, for any claim not supported.
  - A sentence that states nothing checkable has `claims` 0.
- **What is reported.** Each judge's supported claims over all claims, with each note's own
  rate, and the judges' agreement, beside the post-check's drop counts by
  reason (`groundedness.json`). The stricter judge's rate leads. The explainer's and the
  judges' model names are reported with it (ADR-041, ADR-050).

### Failure taxonomy

- **Status: the sampler exists; the test-split sheet is written and labelled after step
  12's runs.** The plan asks for a taxonomy of 30 sampled failures (project plan §5).
  `uv run nox -s eval -- taxonomy --split test` pools the failures of the newest A1 run on
  each library, without faults, and draws 30 with the project seed. A failure is a
  supported note attempt that did not succeed, or a played conversation that did not reach
  its gold final state. It writes `sheet.csv` and `taxonomy.json` (the runs, the pool size,
  the seed) in its run directory.
- **Labelled by rules, then by two judge models** (ADR-053). The `rule` column holds the
  category wherever the scorer's record settles it (a provider error, a misread profile, a
  wrong ask-or-act choice, a planned week's first failed check, a conversation that ended
  without an error). Gemini 3.1 Pro and Claude Opus 5.5 label the other rows under
  `eval/prompts/taxonomy_judge.md`, one file each, `taxonomy_<judge>.csv` beside the sheet.
  `uv run nox -s eval -- taxonomy-score --split <split>` refuses a file that changes the
  sheet or overrules a rule.
- **Protocol.** Each row gives the run, the case, the outcome, the symptoms the scorer
  recorded, the note, the profile fields read differently from gold, and the system's own
  reasons (`details`). Name the earliest step that went wrong in `category`, one of:
  - `parse`: the profile misread the note (a field the gold profile has differently);
  - `clarification`: a question asked where the note could be planned, or none where it
    could not;
  - `retrieval`: the safe candidates were too few or too alike for the week;
  - `safety`: a meal broke an allergy, the diet or an exclusion;
  - `nutrition`: the week stayed outside the energy or macronutrient tolerance;
  - `shopping`: the list missed or misweighed an item;
  - `agent`: a revision turn chose the wrong action or scope;
  - `provider`: an external call failed after its retries, or offline had no recording;
  - `library`: the note is fine but the library holds nothing that fits it;
  - `other`: none of these; say why in `comment`.
- **What is reported.** The count per category and one example of each, from the test
  split, per judge, with how many rows the rules labelled and the judges' agreement and
  Cohen's kappa on the rest.

### Scripted conversations

- **Structure.** Each conversation starts from a note that plans `ok` today. It gives the
  dietitian's turns, the client's hidden dislikes (knowledge-graph ingredients the note never
  mentions) and a gold final state.
- **Turn labels.** Each turn is labelled with the response a good agent gives (act, ask,
  explain, or ask for confirmation before loosening), its scope (meal, day, plan) and the
  typed actions it would use.
- **Gold final state.** The gold state lists what must hold at the end, whatever the agent
  said:
  - excluded ingredients;
  - kept, swapped and skipped meals;
  - ingredients removed from one meal;
  - days whose energy moves;
  - the final diet and allergens;
  - every loosening request and whether it was confirmed;
  - how many turns should be answered with a question.
- **Conventions.** Day 1 is Monday. Meals are named by day and slot. "Kept" and "swapped" are
  relative to the first proposal.
- **Simulated reviewer.** After the script, a deterministic reviewer (build step 11) rejects
  every proposed recipe that contains a hidden dislike. The checks guarantee that each hidden
  dislike is not already forbidden by the profile and appears in at least one recipe the
  reviewer could see.
- **Coverage.** Together the conversations use every action in the final action set
  (ADR-031):
  - pending, confirmed and declined loosenings;
  - questions;
  - explanations.

  cv-001 is the demo's scenario 5.

## Known limitations

- **One annotator, AI-assisted** (see "Provenance and licence").
- **Conversations depend on the first proposal.** They refer to positions in the week, such
  as Wednesday's dinner. If a later planner proposes a locked recipe that a hidden dislike
  rules out, the conversation cannot be satisfied. The evaluation must then report it as
  ill-posed, not as an agent failure.
- **Thin coverage in places.** The notes are English, apart from one. Fish allergy appears in
  only five notes, and households larger than four only in adversarial notes.
- **The gold lists check arithmetic, not taste.** They do not test whether a dietitian would
  buy the amounts listed.
- **The archive library is only partly annotated.** The second recipe library (ADR-023) has
  relevance judgments (`relevance_archive.jsonl`) but no gold lists.
