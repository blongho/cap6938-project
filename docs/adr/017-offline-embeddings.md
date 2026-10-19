# ADR-017: Offline embeddings from committed recipe vectors and replayed query vectors

- Status: Accepted
- Date: 2026-10-18
- Refines: implementation plan §5.3 (retrieval), ADR-008

## Context and problem statement

Retrieval (build step 5) embeds recipes and per-slot queries with a sentence-transformers model
whose revision is pinned to a commit hash. The plan names `BAAI/bge-small-en-v1.5`. The weights
come from Hugging Face and are not committed: they are about 130 MB and carry their own license,
which NOTICE lists.

Two requirements apply. Offline mode must work from a fresh clone with no keys, no network and
no GPU. Evaluation numbers must also replay exactly. A fresh clone has no model to embed with,
so neither requirement can be met by computing vectors on demand.

## Considered options

1. Commit the recipe vectors and replay query vectors from committed fixtures. Use the model
   when it is already on disk, and download it only outside offline mode.
2. Commit the model weights.
3. Fall back to lexical search (BM25) when the model is missing.
4. Switch to an ONNX runtime, such as fastembed, to make the install smaller.

## Decision outcome

Option 1.

- `nox -s index` embeds every recipe. It writes the matrix and a manifest under `data/index/`.
  The manifest records the model id, revision, dimension and a hash of the recipe file. Both
  files are committed.
- A test fails when the recipe file no longer matches the manifest's hash, so CI catches a
  stale index. The test compares hashes, not vectors, because floating-point results differ
  slightly between CPUs and math libraries.
- Query vectors pass through the cache middleware like every other external result. They are
  keyed by model id, revision and query text. Entries for the demo scenarios and the benchmark
  notes are committed under `data/fixtures/`.
- Offline mode never downloads the model. If the pinned revision is already on disk, query
  vectors are computed locally. If it is not, a cache miss raises a typed error that names the
  one-time download command.
- Cached and live modes download the pinned revision on first use.
- The cross-encoder reranker (build step 9) follows the same rules.

### Consequences

- Good: a fresh clone runs the demo scenarios and replays the evaluation without network
  access.
- Good: offline and live runs use the same model and code path, so an offline number means
  the same as a live one.
- Bad: a brand-new note in offline mode needs the one-time model download first.
- Bad: the committed index must be rebuilt whenever recipes change. The hash test enforces
  this.
- Bad: PyTorch is large. On Linux it must come from PyTorch's CPU-only package index. The
  default Linux wheels pull several gigabytes of CUDA packages under NVIDIA licenses, which the
  runtime license check rejects. This is set up when the dependency is added in build step 5.

Option 2 was rejected because the repository would redistribute a third-party model, and every
clone would grow by its size.

Option 3 was rejected because results would change silently depending on whether the model
happens to be installed. An offline number would then not describe the evaluated system.

Option 4 was rejected for now because it changes the planned stack. It is the first fallback
if PyTorch's size causes trouble in CI or Docker.

### Revisit when

PyTorch makes CI or the Docker image too slow or too large, or the project is hosted publicly.
