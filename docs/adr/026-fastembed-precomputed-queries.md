# ADR-026: fastembed (ONNX) instead of PyTorch, and every planning query embedded ahead of time

- Status: Accepted
- Date: 2026-10-19
- Supersedes: ADR-017's choice of sentence-transformers on PyTorch, and its plan to cache query
  vectors per request. ADR-017's committed recipe vectors and stale-index test stand.

## Context and problem statement

Build step 5 needs sentence embeddings for recipes and planning queries. ADR-017 chose
sentence-transformers on PyTorch and named fastembed, an ONNX runtime, as the first fallback
if PyTorch's size caused trouble. Three facts settled the question:

- **Size.** PyTorch adds roughly 0.7–1 GB to every install, to the Docker image and to each
  of the three CI operating systems. ONNX Runtime adds about 50 MB.
- **Licensing and setup.** On Linux, PyTorch needs a CPU-only package index to avoid several
  gigabytes of NVIDIA packages, which the runtime license check rejects. fastembed needs
  nothing special.
- **Grading.** Code runnability is 30% of the grade (REPORT_NOTES), and every extra gigabyte
  and setup step works against a fresh clone running cleanly.

A second observation removes the model from planning altogether. The retrieval query for a
meal slot depends only on the client's diet and the slot ("Dinner recipe suited to the vegan
diet"). The diets and slots are closed vocabularies: 6 diets by 4 slots make 24 queries.

## Decision outcome

The decision was taken on 2026-10-19, at the author's request.

- **The model.**
  - Embeddings use `BAAI/bge-small-en-v1.5` (MIT) through fastembed 0.9.
  - The files are the quantized ONNX export in the Hugging Face repository
    `Qdrant/bge-small-en-v1.5-onnx-Q`, downloaded at commit
    `aa8f8b060edb00e03bfdd08813a2949946c8ba55` into the gitignored `data/models/`.
  - Model, repository and revision are settings.
- **Every query is embedded with the recipes.**
  - `uv run nox -s index` writes `data/index/`, and all three files are committed:
    - the recipe vectors (`recipes.npy`);
    - the vector of all 24 diet and meal-slot queries (`queries.jsonl`);
    - a manifest of model, revision, recipe order and hashes.
  - Planning reads these files and never loads the model, online or offline.
  - A query that is not in the index is a configuration error, not a model call.
- **fastembed stays out of the runtime.**
  - fastembed and ONNX Runtime are in a separate `index` dependency group. It installs by
    default for development and CI, and never into the runtime environment, the Docker
    image or the runtime license check.
  - The runtime gains only NumPy.
- **Platforms are declared.**
  - `tool.uv.required-environments` lists Intel and Apple-silicon macOS, Linux on x86-64
    and arm64, and Windows.
  - The lockfile then resolves versions with wheels for all of them. The newest ONNX
    Runtime (1.31) has no Intel Mac wheel, so 1.23.2 is locked.
- **Stale index check.** A test fails when `recipes.jsonl` no longer matches the manifest's
  hash, when the query texts differ from what the settings produce, or when the manifest
  names another model or revision. As in ADR-017, hashes are compared, not vectors.

### Considered options

1. **fastembed with every query precomputed.** Chosen.
2. **sentence-transformers on PyTorch (ADR-017).** Rejected for the size and setup costs
   above.
3. **fastembed at runtime, with query vectors cached per request.** Rejected for now:
   - it would put the model into the runtime and the image;
   - every possible query is already known, so there is nothing to compute at runtime.

### Consequences

- Good: planning has no model dependency, so the demo starts instantly and offline plans
  equal online ones exactly.
- Good: the image stays small (370 MB on 2026-10-19), and CI installs no PyTorch.
- Good: the cross-encoder reranker in step 9 can follow the same pattern, because its query
  side is the same 24 texts.
- Bad: a query outside the diet and meal-slot template needs a runtime embedder. The free-text
  requests of the revision agent (ADR-024) may need one. That would move fastembed into the
  runtime, with its query vectors cached as ADR-017 described.
- Bad: retrieval on such generic queries mostly separates meal types and cuisines. Diet
  safety comes from the knowledge-graph filter, not from retrieval, and nutrient fit comes
  from the step 9 reranker.

### Standards followed

- Model and data provenance pinned by repository commit and SHA-256.
- The model's license is listed in NOTICE.

### Revisit when

Revisit this decision if:

- planning needs queries outside the diet and meal-slot template;
- the recipe library grows past what an in-memory NumPy matrix serves quickly, around tens of
  thousands of recipes; or
- fastembed drops the model or its pinned source.
