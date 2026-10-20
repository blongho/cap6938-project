# ADR-032: Client preferences, and a reranker whose cross-encoder scores are precomputed

- Status: Accepted
- Date: 2026-10-19
- Refines: ADR-026, which said the step 9 cross-encoder could follow its pattern; ADR-020,
  whose extraction schema gains one field

## Context and problem statement

The implementation plan (§5.3) scores safe candidates with
`w1·cross_encoder + w2·nutrient_fit + w3·preference_match`, with the weights tuned on the dev
split. Three facts shaped how to build it:

- **Preferences were ignored.** The profile had no field for "they love Mexican food", so
  the relevance judgments written in build step 8 could not be met by any ranking
  (REPORT_NOTES, benchmark section).
- **No model at planning time.** ADR-026 keeps every model out of planning and out of the
  runtime image. A cross-encoder run per request would bring ONNX Runtime and a model back
  into the image and add latency to every plan.
- **The query side is closed.** A planning query is a meal slot plus either the diet or one
  preference, and both are closed vocabularies.

## Decision outcome

**Preferences are recipe tags.**

- The tag vocabulary moves into `data/recipes/tags.yaml`, with the words a note may use for
  each tag ("asian" means Chinese, Japanese, Thai and Vietnamese). Codegen renders it into
  `RecipeTag` and a word index, and every recipe's tags must come from it.
- The intake schema gains `likes`, the note's own words, and the profile builder maps them
  to tags, as it maps allergy words through the graph (ADR-020). A like that names no tag is
  dropped without a question.
- `ClientProfile.preferences` holds the tags. Preferences rank recipes and never filter them.
- All 120 gold profiles were annotated with preferences, and the 40 dev parses re-recorded.

**Every planning query is scored ahead of time.**

- `nox -s index` now embeds 156 queries: 24 for diet and slot, and 132 for each preference
  tag that has words, per slot ("Mexican dinner recipe").
- It also runs the cross-encoder `Xenova/ms-marco-MiniLM-L-6-v2`, an ONNX export of
  `cross-encoder/ms-marco-MiniLM-L-6-v2` (Apache-2.0), at commit
  `a09144355adeed5f58c8ed011d209bf8ee5a1fec`. It scores every query against every recipe.
- The 156 × 163 scores, squashed into [0, 1], are committed as `data/index/relevance.npy`,
  hashed in the manifest.
- Planning reads them. The runtime gains no dependency.

**The query and the score.**

- **The dense query** is the diet query moved towards the client's preference queries:
  `normalize(d + mean(p))`. Relevance feedback then pushes it away from rejected recipes
  (ADR-034).
- **The reranker's score** is the weighted mean of four signals, each in [0, 1]:
  - dense similarity, rescaled across the candidates;
  - the cross-encoder's score for the diet query or, with preferences, the mean over the
    preference queries, rescaled;
  - nutrient fit: how close one serving is to the meal's energy target, on the log of the
    portion it would need, and to the macronutrient split when there is one;
  - the share of preferences matched, where two matches count in full.
- **Weights.** A grid search in steps of 0.1 on the 10 dev relevance notes chose dense 0.3,
  cross-encoder 0.3, nutrient fit 0.1 and preference 0.3.
  - nDCG@10 rose from 0.633 (dense order) to 0.913.
  - Recall@20 rose from 0.621 to 0.725.
- **Ablation A3** sets `NUTRICART_RERANK__ENABLED=false`.

### Considered options

1. **Precompute the cross-encoder's scores for every query the planner can ask.** Chosen.
2. **Run the cross-encoder per request.** Rejected: it puts a model in the runtime and the
   image, against ADR-026, for queries that are all known in advance.
3. **Tags only, no cross-encoder.** Rejected: on dev, tags alone reach nDCG@10 0.886 and the
   cross-encoder alone 0.888, and the blend beats both. The cross-encoder gives partial
   credit to recipes adjacent to a preference, such as a chili for "Mexican", which the
   judgments grade 2.
4. **Let the model return tags directly.** Rejected for the reason ADR-020 gives: the model
   would then decide the vocabulary.

### Consequences

- Good: preferences now shape the week, and the reranker is measurable against the
  judgments with the cross-encoder, preference and nutrient signals each switchable.
- Good: planning stays model-free, and offline plans equal online ones exactly.
- Bad: the intake prompt and schema changed, so every recorded parse was re-recorded
  (39 of 40 dev notes parse correctly; dev-037 remains a known miss).
- Bad: the weights were tuned on only 10 dev notes. The judgments were written with AI
  assistance and partly follow the same tags the preference signal uses, which the report
  must disclose.
- Bad: the cross-encoder was trained on MS MARCO, whose terms restrict commercial use of the
  data. The model weights are Apache-2.0, and only scores are committed.

### Revisit when

Revisit this decision when the planner must answer queries outside the closed
vocabularies, such as free-text wishes ranked by the cross-encoder, or when the test-split
ranking metrics show the dev weights do not transfer.
