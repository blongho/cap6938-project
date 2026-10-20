# NutriCart — Implementation Plan

Companion to `PROJECT_PLAN.md`. This document defines the repository layout, the interfaces between components, the algorithm for each step, the tests, and the build order.

## 1. Principles

- **The LLM handles language; code enforces safety.** No LLM output reaches the client without passing the KG checker and the nutrition verifier.
- **Every component is a pure, typed function** with Pydantic inputs and outputs. All components share one `RunContext` that carries the tracer, config, and run ID.
- **External services sit behind adapters** (LLM, FDC, commerce). Each adapter has a cache, a mock, and a fault-injection wrapper.
- **Demo-first:** a crude end-to-end path runs early, and each component is improved behind it.
- **Deterministic evaluation:** fixed seeds, pinned model IDs, temperature 0, and cached responses for reruns.
- **Runs anywhere:** three commands on Linux, macOS (Intel or Apple Silicon), or Windows, with no API keys and no GPU. See §13.
- **DRY:** every fact has exactly one source of truth. See §13.2.
- **Extendible by configuration:** a new LLM provider, diet, allergen, store, or pipeline step is added without editing the orchestrator. See §13.3.
- **Secure by default:** the intake note and all LLM output are untrusted input. See §13.4.

## 2. Stack

| Concern | Choice |
|---|---|
| Language | Python 3.12, pinned in `.python-version` |
| Packaging / environment | `uv` with a committed `uv.lock`; project metadata in `pyproject.toml` (PEP 621) |
| Task runner | `nox`, which is Python and cross-platform, so there is no Make dependency on Windows |
| Containers | Multi-arch Docker image (amd64 + arm64), `compose.yaml`, and a Dev Container for VS Code or Codespaces |
| Schemas / config | Pydantic v2, pydantic-settings; layered YAML config + environment variables |
| LLM providers | `groq` (default for evaluation), `ollama` (fully local, no key), `replay` (committed fixtures, offline). Model IDs are pinned in config. |
| Embeddings | `fastembed` (ONNX) with `BAAI/bge-small-en-v1.5`, CPU, files pinned to a repository commit. Used only to build the committed index; planning never loads the model (ADR-026) |
| Reranker | Cross-encoder (e.g. `cross-encoder/ms-marco-MiniLM-L-6-v2`), revision pinned, plus feature scores |
| Vector index | NumPy (fits in memory at a few thousand recipes); FAISS optional |
| Knowledge graph | YAML source files → NetworkX `MultiDiGraph`; Turtle export for inspection |
| Cache | SQLite (FDC responses, LLM responses, embeddings) |
| Interfaces | Typer CLI, FastAPI (OpenAPI 3.1), Streamlit demo; all three call the same application service |
| Observability | OpenTelemetry SDK spans → JSONL exporter (OTLP optional); structured JSON logs |
| Quality | pytest, Hypothesis, ruff, mypy (strict), pre-commit |
| Supply chain | pip-audit, gitleaks, pip-licenses, CycloneDX SBOM, Dependabot |

## 3. Repository layout

```text
nutricart/
├── LICENSE                      # MIT (code)
├── LICENSES/ · REUSE.toml       # REUSE spec: SPDX license info for every file, including data
├── NOTICE                       # third-party attributions: USDA FDC, model licenses, recipe sources
├── CITATION.cff · CHANGELOG.md  # Keep a Changelog + SemVer
├── CONTRIBUTING.md · SECURITY.md · CODE_OF_CONDUCT.md
├── .github/
│   ├── workflows/ci.yml         # OS × Python matrix: lint, types, tests, security, fresh-clone demo
│   ├── workflows/release.yml    # build wheel + image, SBOM, publish to GHCR on tag
│   └── dependabot.yml
├── .devcontainer/devcontainer.json
├── Dockerfile · compose.yaml    # non-root, slim, multi-arch
├── .python-version · pyproject.toml · uv.lock
├── noxfile.py                   # sessions: lint, types, tests, security, index, demo, eval, docs
├── .pre-commit-config.yaml
├── .env.example                 # GROQ_API_KEY, FDC_API_KEY, KROGER_CLIENT_ID, KROGER_CLIENT_SECRET (no values)
├── config/
│   ├── base.yaml                # all defaults, in one place
│   ├── profiles/{offline,cached,live}.yaml
│   └── ablations/A0..A5.yaml    # overrides only: each states what differs from base
├── docs/                        # PROJECT_PLAN.md, IMPLEMENTATION_PLAN.md, adr/ (MADR format)
├── data/
│   ├── recipes/                 # raw + normalized recipes.jsonl
│   ├── kg/                      # ingredients.yaml, allergens.yaml, diets.yaml
│   ├── benchmark/               # notes.jsonl, gold_profiles.jsonl, gold_lists.jsonl,
│   │                            # gold_fdc.jsonl, hidden_allergens.jsonl, relevance.jsonl
│   │                            # + DATA_CARD.md (CC BY 4.0)
│   ├── fixtures/                # committed: FDC + LLM response cache for offline demo/eval;
│   │                            # hand-written Kroger-shaped fixtures (no real Kroger data)
│   └── cache/                   # local live-mode cache (gitignored)
├── src/nutricart/
│   ├── config.py                # Settings: layered YAML + env; validated; fails fast in live mode
│   ├── domain/models.py         # all shared Pydantic models (single source of truth)
│   ├── domain/errors.py         # typed error hierarchy + stable error codes
│   ├── ports/                   # Protocols: LLMProvider, NutrientSource, CommercePort,
│   │                            #   Retriever, Reranker, Checker, Step
│   ├── adapters/
│   │   ├── llm/{groq,ollama,replay}.py
│   │   ├── nutrients/fdc.py
│   │   └── commerce/kroger.py
│   ├── middleware/              # written once, wrapped around any adapter:
│   │   └── {retry,cache,faults,tracing,ratelimit}.py
│   ├── registry.py              # name → implementation, via Python entry points
│   ├── prompts/                 # versioned Jinja templates; the hash is recorded in each trace
│   ├── observability/           # OTel setup, JSON logging, redaction filter
│   ├── parser/intake.py
│   ├── kg/{loader,reasoner}.py
│   ├── retrieval/{index,dense,rerank}.py
│   ├── planner/{feasibility,selector,portions,repair,propose}.py
│   ├── nutrition/{linker,verifier}.py
│   ├── shopping/{units,builder,export}.py
│   ├── explain/rag.py
│   ├── baselines/single_prompt.py
│   ├── agent/{actions,loop,tools,session,feedback,attention}.py   # revision agent (ADR-024, ADR-034)
│   ├── pipeline.py              # orchestrator: runs the step list from config + repair loop
│   ├── service.py               # application service: the single entry point used by all interfaces
│   └── interfaces/{cli,api,ui}/ # Typer CLI, FastAPI, Streamlit; thin, no business logic
├── eval/
│   ├── run.py                   # nutricart eval --config config/ablations/A1.yaml --split test
│   ├── metrics/                 # one module per component
│   └── reports/                 # generated tables + failure samples + run manifest
└── tests/{unit,integration,e2e}/
```

## 4. Core data models (`domain/models.py`)

```python
class ClientProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    servings: conint(ge=1, le=8)
    kcal_per_day: conint(ge=1000, le=4000)
    diet: Literal["omnivore","vegetarian","vegan","pescatarian","gluten_free","low_carb"]
    allergens: set[AllergenClass]            # enum: milk, egg, fish, shellfish, tree_nut,
                                             #       peanut, wheat, soy, sesame
    exclusions: set[str]                     # normalized ingredient names
    meal_slots: dict[MealType, conint(ge=0, le=7)]   # e.g. {"dinner": 5}
    macro_targets: MacroTargets | None       # % energy; defaults by diet
    ambiguities: list[str] = []              # set by parser; non-empty → clarify

class Recipe(BaseModel):  id, title, meal_types, servings, ingredients: list[IngredientLine], steps_url
class IngredientLine(BaseModel): raw, name, quantity: Decimal, unit: str, kg_id: str | None
class Violation(BaseModel): recipe_id, ingredient, rule, kg_path: list[str]   # explainable
class NutrientTotals(BaseModel): kcal, protein_g, fat_g, carb_g          # Decimal
class MealPlan(BaseModel): slots: list[PlannedMeal]; totals; deviations; repair_rounds
class ShoppingList(BaseModel): items: list[ShoppingItem]                  # name, qty, unit
class PlanResult(BaseModel):
    status: Literal["ok","needs_clarification","infeasible","error"]
    profile, plan, shopping_list, commerce: CommerceResult | None, explanation, rejected: list[Violation],
    trace_id: str
```

Quantities use `Decimal`, never `float`. All models reject unknown fields.

## 5. Components

### 5.1 Intake parser (`parser/intake.py`) — LLM

- Uses JSON-mode / structured output against the `ClientProfile` JSON schema, followed by Pydantic validation.
- On a validation failure it re-prompts once with the error, then raises `ParseError`.
- Synonyms are normalized after validation ("dairy" → `milk`, "nuts" → `tree_nut` + `peanut`, flagged as an ambiguity).
- The note's likes ("Mexican food", "quick dinners") map to recipe tags and become the profile's preferences, which rank recipes and never filter them (ADR-032).
- **Conflict detection** is deterministic and runs before planning, over the whole library (`planner/feasibility.py`, ADR-033). A profile whose restrictions leave too few safe recipes, or an unreachable energy target, gets a templated question naming the single restrictions whose relaxation would make room. Vegan + 2,800 kcal + no legumes, nuts or soy is demo scenario 3.
- **Metric:** field-level P/R/F1 against `gold_profiles.jsonl`.

### 5.2 Knowledge graph (`kg/`) — symbolic

- **Nodes:** `Ingredient`, `AllergenClass`, `Diet`.
- **Edges:** `isA` (ghee → butter → dairy_product), `derivedFrom` (whey → milk), `containsAllergen`, `violatesDiet`, `aliasOf`.
- **Source of truth:** hand-curated YAML, with each entry citing a reference such as FDA allergen guidance. The YAML is loaded into a NetworkX graph at startup and validated: no cycles in `isA`, and every alias resolves.
- **Reasoner API:**
  ```python
  compile_constraints(profile) -> ForbiddenSet           # closure over isA/derivedFrom
  check(recipe, forbidden) -> list[Violation]            # each with kg_path for display
  ```
- **Ingredient resolution:** exact name/alias match first, then embedding nearest-neighbour with a threshold. An unresolved ingredient becomes a `Violation(rule="unknown_ingredient")`, so the system fails closed rather than open.
- **Metric:** precision and recall on `hidden_allergens.jsonl`, and the A2 ablation against a keyword checker.

### 5.3 Retrieval and reranking (`retrieval/`) — dense + rerank

- **Offline (`nox -s index`):** embed each recipe's title, meal types, ingredients and tags into a committed NumPy matrix, and embed the query for every diet and meal slot (24 in all) next to it. Planning only reads `data/index/` (ADR-026).
- **Query:** build one query per meal slot from the profile (diet, cuisine preferences, meal type), retrieve the top 50, and apply the KG hard filter. The query vector is the diet query moved towards the preference queries and away from rejected recipes (Rocchio feedback).
- **Reranker score** (ADR-032):

  `s = w1·dense + w2·cross_encoder(query, recipe) + w3·nutrient_fit(recipe, slot_target) + w4·preference_match`

  Every query is known in advance, so `nox -s index` runs the cross-encoder over every query and recipe and commits the scores; planning runs no model. The weights are tuned on the dev split only (dense 0.3, cross-encoder 0.3, nutrient fit 0.1, preference 0.3).
- **Metric:** Recall@20 and nDCG@10 against `relevance.jsonl`, plus the A3 ablation.

### 5.4 Planner (`planner/`) — recommendation + numeric

- **`selector.py`:** greedy weekly selection with MMR (λ ≈ 0.7) to avoid repeats and the same main protein two days running.
- **`portions.py`:** per-meal energy target = `kcal_per_day × slot_share × servings` (slot shares in config, e.g. dinner 0.35), times a revision's energy shift. A scale factor `s` is clamped to [0.5, 2.0], and each recipe is rounded to practical portion sizes.
- **`repair.py`:** swaps meals on days outside tolerance, and for missed macronutrient averages, with better-fitting safe candidates, for at most 2 rounds (ADR-033).

### 5.5 Nutrition (`nutrition/`) — entity linking + verification

- **Nutrient table (ADR-025):** the linker runs when the table is built, not while planning. `nox -s record -- nutrients` records the FDC responses, and codegen replays them into `data/nutrition/ingredients.jsonl`: one row per library ingredient, with nutrients per 100 g and a cited gram weight for each unit the recipes use. Gaps fail the build until a reviewed override in `data/nutrition/overrides.yaml` closes them.
- **Linker:** the naive linker (step 6) scores FDC search hits by words: the hit must contain the whole name, should lead with it, and should be in raw form (or canned, when recipes measure in cans). The hybrid linker (step 10) adds `α·lexical (rapidfuzz) + β·embedding cosine + data-type prior`. Unit-to-gram conversion uses FDC portion data: the same-named measure, then volume density, then the portion named by the unit's word.
- **Verifier:** computes plan totals and checks energy and macro targets within ±10%, returning per-slot deviations.
- **Repair loop** (in `planner/repair.py`, ADR-033): for each day outside tolerance, try the day's unlocked meals against the next-ranked unused safe candidates and keep the swap that brings the week closest to its targets, for at most 2 rounds. If that still fails, return `status="infeasible"` with the reason.
- **Metric:** accuracy@1/@5 on `gold_fdc.jsonl`, tolerance rate, repair success rate, and the A4 ablation.

### 5.6 Shopping list (`shopping/`)

- Merges by `kg_id` and scales to servings. Units are converted with a small project table plus the nutrient table's gram weights; `pint` was not needed (ADR-028).
- Converts to shoppable units (e.g. 340 g → 12 oz) and rounds up to purchasable amounts.
- **Metric:** item F1 and quantity accuracy within 5% on `gold_lists.jsonl`.

### 5.7 Commerce adapters (`adapters/commerce/`)

The commerce step sits behind a store-neutral port, so the store can be swapped later without touching the pipeline. Kroger is the only store implemented:

A store only searches. Choosing each item's product is NutriCart's own matcher
(`shopping/match.py`), shared by every store (ADR-027). The optional cart adds a port method in
build step 13.

```python
class CommercePort(Protocol):  # ports/commerce.py
    @property
    def name(self) -> str: ...
    def search(
        self, term: str, *, location_id: StoreLocationId | None, limit: int
    ) -> ProductSearchResult: ...  # StoreProduct(product_id, description, brand, size)


class ProductMatch(FrozenModel):  # domain/models.py
    item: ShoppingItem
    matched: bool  # matched ⇔ product_id is set
    product_id: ProductId | None
    description: Label | None
    size: Label | None
    packages: int | None  # how many cover the quantity; set exactly when matched
    confidence: float  # a score in [0, 1], not nutrient arithmetic


class CommerceResult(FrozenModel):
    provider: Label
    matches: tuple[ProductMatch, ...]  # every list item, matched or not
    cart_items_added: int
    cart_url: HttpsUrl | None
    idempotency_key: IdempotencyKey
```

`PlanResult.commerce` holds the `CommerceResult`. Only an `ok` plan may carry one, and an `ok` plan without one is the degraded case (store unavailable).

| Adapter | Mode | What it does |
|---|---|---|
| `kroger` | offline (replay) / cached / live | **Product matching:** search the Kroger Products API with a client-credentials token (scope `product.compact`) near a chosen store location, then pick the best product with the same scoring as the FDC linker (lexical + embedding + size fit). **Cart (optional):** add the matched items to the user's own Kroger cart through an OAuth authorization-code login on `localhost` with minimal cart scope. No purchase is ever made. |

- **CSV/printable export is not a store adapter.** It lives in `shopping/export.py`, is produced for every `ok` plan, and is the fallback when the store fails.
- **Product matching reuses the linker's scoring code** (DRY). Matching quality is the product-match rate, from a manual audit of 30 plans.
- **Kroger credentials** come from environment variables. OAuth refresh tokens are kept in the OS keychain (`keyring`), never in files or the repo.
- **Retries:** the idempotency key is a hash of the plan, so a retried cart call never adds items twice. Requests time out at 10 s and back off on 429/5xx.
- **Offline mode needs no separate mock.** The shared replay/cache middleware (§6) serves fixtures of invented products, rendered by codegen from `data/commerce/products.yaml` in the port's result shape, so offline and live runs go through the same matcher (DRY, ADR-027).
- **Real Kroger responses are never committed or cached:** the developer terms forbid permanent copies and redistribution, so offline fixtures are hand-written, and a failed live call degrades instead of falling back to a fixture (ADR-022).
- **Kroger has no shareable list link** (unlike Instacart), so the hand-off is the store-matched list as CSV/printable, plus an optional cart in the user's own account.

### 5.8 Grounded explanation (`explain/rag.py`) — RAG

- The context passed to the model is the selected recipes, nutrient totals, and KG rejections. The prompt requires every claim to cite a context item ID.
- A post-check confirms that each cited ID exists and that every number appears in the context. Unsupported sentences are dropped.
- **Metric:** claim-level groundedness on 30 plans, labelled manually.

### 5.9 Baseline (`baselines/single_prompt.py`) — A0

One LLM call takes the note and returns a plan plus a shopping list. Its output goes through the same KG checker, verifier, and list metrics for scoring only; the baseline never sees the results.

### 5.10 Revision agent (`agent/`) — AI agent + recommendation (ADR-024)

- **`actions.py`:** the closed action set as a discriminated union: `swap_recipe`, `remove_ingredient`, `add_exclusion`, `set_diet` (stricter only), `set_energy`, `lock_recipe`, `skip_meal`, `explain`, `ask` and `relax` (ADR-031). The model emits a flat decision through strict structured output, as the parser does, never through provider-native tool calling; code turns it into a typed action and validates it (ADR-034).
- **`loop.py`:** one turn is at most N actions, where N is a setting. After each action, the tool results go back to the model, which picks the next action or replies. Tightening actions apply at once. `relax` creates a pending confirmation that only the UI can resolve. Every plan version passes the fail-closed `PlanResult` gate.
- **`tools.py`:** each action re-plans the week through the planner with `PlanEdits` (fixed, locked and skipped meals, rejected recipes, energy shifts, a meal's wish, substituted recipes), so every version passes the full safety chain (ADR-034).
- **`session.py`:** in-memory plan versions with diffs (recipes, list items, nutrition), rejected recipes and pending confirmations. Nothing persists after the session. "Add to note" returns the intake note with the changes appended.
- **`feedback.py`:** rejected recipes are never re-proposed. Rocchio feedback moves the slot's query vector away from rejected embeddings, with a configured weight. A configured number of rejections under one KG ancestor triggers an `ask` ("Exclude fish?").
- **Substitution:** the candidates are KG siblings under the same `is_a` parent, ranked by FDC nutrient similarity. The reasoner vetoes them and the verifier re-checks.
- **Attention routing:** up to N recipes, where N is a setting, are flagged for review: low preference match, nutrition near the tolerance edge, ties to an open intake question, or a substitution.
- **Metrics:**
  - final-state success on scripted conversations, and pass^k;
  - actions to approval with the simulated reviewer;
  - ask-or-act and scope accuracy;
  - loosening without confirmation, which must be 0;
  - ablations A6 and A7.

## 6. Orchestration, reliability, tracing

- **`pipeline.run(note, mode) -> PlanResult`** runs the steps in order. Each step is wrapped in `tracer.span(step)`.
- **`service.revise(session, request) -> PlanResult`** runs one revision turn (§5.10). The request is a button action or a free-text message. Each agent action gets its own span under the turn.
- **Errors:**
  - `ParseError` and `ConstraintConflict` return `needs_clarification`.
  - `InfeasiblePlan` returns `infeasible`.
  - `ExternalServiceError`, after bounded retries, returns `error` with a stable code.
  - Stack traces and keys are never surfaced to the user.
- **Retries:** at most 3 attempts with exponential backoff and jitter, and per-call timeouts (LLM 20 s, FDC 10 s, commerce 10 s). Only idempotent calls are retried.
- **Fault injection:** `FaultInjector(adapter, p_timeout, p_429, p_5xx, p_malformed, seed)` is configured per run and has a toggle in the UI.
- **Trace span fields:** `run_id, step, started_at (UTC), duration_ms, tokens_in, tokens_out, cost_usd, status, error_code, attempt`. Spans are written to `eval/traces/*.jsonl`.
- **What is logged:** the raw intake note is not logged at INFO level (only its hash). Keys come from the environment only.
- **Modes:**
  - `offline`: committed fixtures only; a miss is a `CACHE_MISS` error, never a network call
  - `cached`: use the cache when available, otherwise call the live service
  - `live`: call the live services, falling back to a committed reply for the same request when a call fails after its retries

  The default is `live`. Without its keys, and unless a mode is set explicitly, startup falls back to `offline` (ADR-019).

## 7. Demo app (`ui/streamlit_app.py`)

- **Left panel:** a note input box with a dropdown of 4 scripted scenarios, a mode selector, a fault toggle, and an "LLM-only baseline" comparison toggle.
- **Right panel tabs:** Profile · Recipes (kept / rejected with KG path) · Nutrition (bars vs. target, repair rounds) · Shopping list (store matches + export) · Explanation (with citations) · Trace (step timeline, tokens, cost).
- **Review and revise (M3′, ADR-024):**
  - Recipe cards offer approve, swap and remove-ingredient, with flagged recipes first.
  - A chat panel takes revision requests. Offline mode offers the scripted turns as suggestion chips.
  - Pending confirmations appear as a card the dietitian must click.
  - One "Approve plan" action gates export and the cart.
- **Target:** under 15 s end to end in `offline` mode, measured in CI by an e2e test.

## 8. Testing

| Level | Covers |
|---|---|
| Unit | Schema validation and edge cases; KG closure (whey → milk); checker explanations; unit conversion; portion maths; MMR; linker scoring; retry/backoff; idempotency key stability |
| Integration | Each adapter against recorded responses; parser with MockLLM (valid, malformed-then-fixed, malformed-twice); repair loop convergence and termination |
| End-to-end | The 5 demo scenarios in offline mode: status, zero violations, shopping list complete, latency budget. Scenario 5 replays the scripted revision turns. |
| Property-based | Hypothesis: no plan containing a forbidden ingredient ever reaches `status="ok"`, including after any random sequence of revision actions; no `relax` changes the profile without a confirmation |
| Regression | Every failure in the taxonomy becomes a test case |

The commands are `nox -s lint types tests` (ruff, mypy, pytest). These run in GitHub Actions on every push and pull request, across Ubuntu, macOS, and Windows on Python 3.12.

### Open-source checks

- **Secret scanning:** gitleaks in pre-commit and CI. The fixture recorder strips auth headers and keys before writing.
- **Dependency licenses:** `pip-licenses` in CI fails the build on any copyleft or unknown license in runtime dependencies.
- **Fresh-clone test:** a CI job clones the repository, installs it, and runs the e2e demo scenarios in `offline` mode with **no API keys set**.
- **Data provenance:** every recipe row carries `source` and `license` fields, and CI rejects rows whose license is not on the allowlist.

## 9. Evaluation harness (`eval/`)

- `python -m eval.run --config eval/ablations/A1.yaml --split test --k 5` writes per-note results, a metrics JSON, and traces.
- `python -m eval.report` builds the component table, the ablation table, cost and latency (p50/p95), pass^k, and fault-recovery figures, and samples 30 failures for manual labelling into the taxonomy.
- Revision is evaluated on 30 scripted conversations, graded on the final plan state. A deterministic simulated reviewer rejects recipes containing a scripted client's hidden dislikes and counts the actions needed to reach approval (ADR-024).
- The dev split is used for tuning only, on the project library. Test results are reported once per configuration.
- Every run names its recipe library: `project` (ADR-021) or `archive` (ADR-023). The report shows both side by side. Notes the archive cannot support are counted separately, not as failures.

## 10. Build order

| # | Task | Milestone | Done when |
|---|---|---|---|
| 1 | Repo skeleton: uv project, noxfile, config layering, models, errors, ports, middleware stubs, OTel tracer; LICENSE, NOTICE, REUSE, `.gitignore`, pre-commit (ruff, mypy, gitleaks); Dockerfile + Dev Container; CI matrix | Checkpoint Oct 18 | `nox -s lint types tests` green on all 3 OSes; secret scan clean; `docker compose up` starts the API |
| 2 | Choose recipe source; normalize 150+ recipes | M2′ | `recipes.jsonl` validates |
| 3 | KG v1 (≈150 ingredients, 9 allergens, 6 diets) + reasoner | M2′ | Closure unit tests pass |
| 4 | Parser + MockLLM + Groq adapter + cache | M2′ | 10 dev notes parse |
| 5 | Dense retrieval + KG filter + greedy selector + portions | M2′ | A plan is produced for scenario 1 |
| 6 | FDC adapter + naive linker + verifier | M2′ | Totals are computed |
| 7 | List builder + Kroger adapter on hand-written fixtures + CSV export + Streamlit v1 | M2′ (Nov 1) | **Scenario 1 demo runs end to end** |
| 8 | Benchmark notes (120) + gold annotations; 30 scripted revision conversations with hidden dislikes and gold final states (ADR-024) | M2′ → M3′ | Files are complete and validated |
| 9 | Reranker, MMR, repair loop, conflict detection; revision agent with typed actions, plan versions, review cards, relevance feedback and attention routing (ADR-024) | M3′ | Scenarios 2–3 and 5 work |
| 10 | Linker v2 (hybrid), KG v2 (≈400 ingredients), RAG explanation; archive evaluation library imported at its pinned commit (ADR-023) | M3′ | Dev metrics reported on both libraries; import drop counts recorded |
| 11 | Fault injector, A0 baseline, eval harness, simulated reviewer | M3′ → M4′ | Scenario 4 works; A0/A1 run on dev; conversations replay offline |
| 12 | Full test runs A0–A7, k = 5, fault runs, taxonomy | M4′ | Report tables are generated for both libraries |
| 13 | Kroger adapter: register app, product matching (cart via OAuth optional) | M3′ → M4′ | Product-match audit (n = 30) |
| 14 | Demo polish, backup video, report, slides | M5′ | Dress rehearsal under the time limit |
| 15 | Release prep: README, data card, NOTICE audit, CITATION, history secret scan | M5′ | Fresh-clone CI job green; repository can be made public |

## 11. Decisions recorded

- **ADR-001:** The LLM does not select recipes. Selection is done by retrieval, KG filtering, and reranking, in response to the instructor's feedback.
- **ADR-002:** The KG is hand-curated YAML, not a learned KGE, for correctness and explainability within the timeline.
- **ADR-003:** Unknown ingredients fail closed.
- **ADR-004:** The mock Instacart adapter is the default, and the demo runs offline. *Superseded by [ADR-014](adr/014-kroger-replaces-instacart.md).*
- **ADR-005:** Nutrient arithmetic uses `Decimal`.
- **ADR-006:** The project is open source. Code is MIT and data is CC BY 4.0. Only redistributable data is committed. Instacart material is never committed, and the demo and evaluation are reproducible without keys. *ADR-014 applies the same rule to Kroger keys, tokens and responses.*
- **ADR-007:** Hexagonal architecture (ports and adapters). Cross-cutting concerns (retry, cache, faults, tracing, rate limiting) are middleware composed around adapters, never duplicated inside them.
- **ADR-008:** `uv` + lockfile + `nox` + Docker for reproducibility. The `replay` and `ollama` providers mean no external key is ever required to run.
- **ADR-009 to ADR-013** (added during build step 1) are recorded as files in `docs/adr/`: vocabulary codegen, middleware interceptors, layered configuration, documentation licensing and the step-1 dependency set.
- **ADR-014** replaces Instacart with Kroger behind the store-neutral commerce port (`docs/adr/014-kroger-replaces-instacart.md`).
- **ADR-015** sets the KG v1 structure and modelling rules, including diet inclusion (vegan includes vegetarian includes pescatarian) (`docs/adr/015-knowledge-graph-v1.md`).
- **ADR-016** allows certifi (MPL-2.0), and only certifi, as a named runtime license exception (`docs/adr/016-certifi-license-exception.md`).
- **ADR-017** makes retrieval work offline: recipe vectors are committed, query vectors are replayed, and offline mode never downloads a model (`docs/adr/017-offline-embeddings.md`).
- **ADR-018** pins `openai/gpt-oss-20b` (default) and `openai/gpt-oss-120b` (large, for ablation A5) on Groq, because Groq retired the Llama models (`docs/adr/018-groq-models.md`).
- **ADR-019** makes the live services the default, with the offline demo as the fallback at startup and per call (`docs/adr/019-live-default-offline-fallback.md`).
- **ADR-020** sets how intake parsing works: the model extracts the note's words, the knowledge graph maps them, and replies are committed as one fixture per request (`docs/adr/020-intake-parsing.md`).
- **ADR-021** makes the recipe library project-written (CC BY 4.0), authored as YAML and normalized by codegen, with every ingredient resolved through the knowledge graph (`docs/adr/021-project-written-recipes.md`).
- **ADR-022** turns Kroger's developer terms into design rules: no committed or cached Kroger content, no fixture fallback for commerce, label checks on matched products, no endorsement claims (`docs/adr/022-kroger-terms.md`).
- **ADR-023** adds a second recipe library for evaluation only: a rule-selected, pinned import from open-recipe-archive (Unlicense, public-domain cookbooks). RecipeNLG is rejected because of its license and the state of its distribution (`docs/adr/023-archive-evaluation-library.md`).
- **ADR-024** adds a conversational revision agent. The LLM chooses typed actions over the pipeline's tools; tightening applies at once and loosening needs the dietitian's confirmation; rejections feed back into ranking; the dietitian approves the plan once (`docs/adr/024-conversational-revision-agent.md`).
- **ADR-025** builds nutrition from a committed ingredient table: the linker runs over recorded FDC responses at build time, unit weights come from FDC portions, and gaps are closed by reviewed, counted overrides (`docs/adr/025-committed-nutrient-table.md`).
- **ADR-026** replaces PyTorch with fastembed (ONNX) for building the index, and embeds every diet and meal-slot query ahead of time, so planning never loads a model (`docs/adr/026-fastembed-precomputed-queries.md`).
- **ADR-027** makes the commerce port a store search only, with one shared matcher (the linker's word score plus package-size fit) and offline products that are invented and rendered by codegen (`docs/adr/027-store-search-port-and-shared-matcher.md`).
- **ADR-028** converts shopping-list units with a small project table and the nutrient table's gram weights instead of `pint`, and rounds up by how people buy (`docs/adr/028-shopping-list-units.md`).
- **ADR-029** packages the Streamlit demo in its own dependency group and image target, with usage statistics and the public-address lookup off (`docs/adr/029-streamlit-demo-packaging.md`).
- **ADR-030** balances portions within each day and makes any remaining deviation `infeasible` until the repair loop exists (`docs/adr/030-plan-outcomes-before-repair.md`).
- **ADR-031** fixes the revision agent's ten actions from the scripted conversations, adding `skip_meal` and a tighten-only `set_diet` (`docs/adr/031-revision-action-set.md`).
- **ADR-032** adds client preferences as recipe tags and a reranker whose cross-encoder scores are computed with the index, so planning still runs no model (`docs/adr/032-preferences-and-precomputed-reranker.md`).
- **ADR-033** adds library-wide conflict detection before planning, a legume family node in the graph, and the repair loop, which supersedes ADR-030's no-repair rule (`docs/adr/033-conflict-detection-and-repair.md`).
- **ADR-034** sets how the revision agent runs: a flat decision schema, tools that re-plan through edits, sessions in memory, and recorded turns for the offline demo (`docs/adr/034-revision-agent-runtime.md`).
- **ADR-035** gives foods sold in several forms a buy-as name (ground cinnamon, not cinnamon sticks), shows what to buy apart from what the week needs, and lists pantry staples last under "Check the pantry" (`docs/adr/035-buy-as-names-and-pantry.md`).
- **ADR-036** searches one configured Kroger store, carries each product's price, and shows an estimated weekly cost; prices are never kept (`docs/adr/036-store-prices-and-weekly-cost.md`).
- **ADR-037** searches the store in parallel at up to 10 searches per second, and lets a revision reuse the session's matches for unchanged items, so a live plan takes about 8 s and a swap under 2 s (`docs/adr/037-parallel-store-searches-and-match-reuse.md`).
- **ADR-038** shows each meal's next-best safe recipes with the reasons for their rank and each item's runner-up products; picking a recipe is a swap with a `recipe_id`, and picking a product makes a new version (`docs/adr/038-recipe-and-product-alternatives.md`).
- **ADR-039** sets how the archive library is imported: rules as data, old measures converted by fixed factors, historical synonyms that resolve only for the import, names that fail closed, estimated yields from the nutrient table, and `nox -s archive` with a checksum manifest (`docs/adr/039-archive-import-details.md`).
- **ADR-040** sets knowledge graph v2: 472 ingredients chosen from the archive's unknown names and from prepared foods that hide allergens, fail-closed modelling rules for ambiguous foods, and no embedding fallback for unresolved names (`docs/adr/040-knowledge-graph-v2.md`).
- **ADR-041** sets the grounded plan explanation: written on demand for a session's current version, from facts code builds with every comparison already made, with a post-check on citations, citation count and numbers; the agent's answers get the number check too (`docs/adr/041-grounded-plan-explanations.md`).
- **ADR-042** reads how many meals a day a client eats: meals that are all the client eats share the whole day, a count without its meals is asked about, a target below 1200 kcal carries a warning, and answers to questions are added after the note, never edited into it. A meal carrying the whole day may be a larger portion, up to three servings, flagged for review (`docs/adr/042-meals-per-day-and-answers.md`).
- **ADR-043** reads a missing archive amount from the method under a strict rule, with its accuracy measured by hand on a held-out sample (`docs/adr/043-amounts-from-the-method.md`).
- **ADR-044** makes vegetable oil soybean oil, and canola and sunflower oil separate ingredients (`docs/adr/044-vegetable-oil-is-soybean-oil.md`).
- **ADR-045** makes demo scenario 4 deterministic: scripted faults, offline faults in front of the fixtures, and a fault toggle that outranks the environment (`docs/adr/045-fault-scenario-and-forced-settings.md`).
- **ADR-046** places the harness in `nutricart.evaluation`, scores A0 and A1 with the same checker and verifier against the gold profile, defines the simulated reviewer, and keeps the test split to one run per configuration (`docs/adr/046-evaluation-harness.md`).

## 12. Open items

- The repository is private until grades are released. Confirm the course policy on publishing before making it public.
- Read the Kroger API documentation for any attribution it requires (ADR-022 §6b), and re-read the terms before the evaluation runs.
- Check whether the course's fixed checkpoint dates require realigning the M2′–M5′ dates.
- Public hosting is deferred until after grading. For the course, the demo runs locally (native or `docker compose up`). Options to revisit afterwards: a Docker app host (Hugging Face Spaces or Fly.io), plus a project page on the author's shared hosting, plus an optional lite API via Passenger and ONNX if the hosting's resource limits allow.

## 13. Engineering standards

### 13.1 Reproducibility: runs on any device

**Three ways to run it, all key-free by default:**

```bash
# A. Native: Linux, macOS (Intel or Apple Silicon), Windows
uv sync --frozen && uv run nox -s demo

# B. Docker: anything with Docker or Podman
docker compose up            # UI on http://localhost:8501, API on :8000

# C. Dev Container: VS Code or GitHub Codespaces, zero local setup
```

- **Pinned everything:**
  - the Python version (`.python-version`)
  - all dependencies, with hashes (`uv.lock`)
  - Hugging Face model revisions (commit hashes)
  - LLM model IDs
  - prompt template hashes
  - Docker base image by digest
- **CPU-only:** no CUDA requirement. Every model is small enough for a laptop.
- **Data integrity:** `data/MANIFEST.sha256` lists a checksum for every data file. `nox -s verify-data` checks it, and CI runs it.
- **Run manifest:** every demo or evaluation run writes `run_manifest.json` with:
  - git SHA and dirty flag
  - lockfile hash
  - config hash
  - model IDs and revisions
  - prompt hashes
  - seed, OS, Python version
  - UTC timestamp

  A result without a manifest is not reported.
- **Determinism:** seeds for Python and NumPy are set in one place. LLM temperature is 0. The `replay` provider returns byte-identical responses from fixtures, so `nox -s eval -- --provider replay` reproduces the reported tables exactly.
- **CI matrix:** {Ubuntu, macOS, Windows} × Python 3.12, plus the fresh-clone job running in both `amd64` and `arm64` containers.
- **Local LLM path:** the `ollama` provider runs the same model family locally, for anyone who wants live inference without a Groq key. Results are reported per provider, never mixed.

### 13.2 DRY: one source of truth per fact

| Fact | Single source | Derived from it |
|---|---|---|
| Data shapes | `domain/models.py` (Pydantic) | LLM structured-output JSON Schema, FastAPI OpenAPI, CLI JSON output, fixture validation, docs |
| Allergen classes and diets | `data/kg/*.yaml` | The `AllergenClass` and `Diet` types (generated by `nox -s codegen`, checked by a drift test; ADR-009), parser normalization, UI dropdowns, benchmark validators |
| Defaults and tunables | `config/base.yaml` | Profiles and ablations, which hold overrides only |
| Retry, cache, faults, tracing | `middleware/` | Wrapped around every adapter by composition |
| Prompts | `prompts/*.j2` | Hashed into traces and manifests |
| Error codes | `domain/errors.py` | The API envelope, UI messages, docs |
| Business logic | `service.py` + components | The CLI, API, and UI hold none of it |
| Version | `pyproject.toml` | Package metadata, the Docker label, the UI footer |

### 13.3 Extendibility: add, don't edit

| To add… | You do… | Orchestrator change |
|---|---|---|
| An LLM provider (e.g. OpenAI, vLLM) | Implement `LLMProvider` and register an entry point | None |
| A store (e.g. Walmart, a regional grocer) | Implement `CommercePort` and register it | None |
| An allergen, diet, or ingredient | Edit KG YAML; tests regenerate | None |
| A recipe source | Write a loader to the `Recipe` schema, with `source` and `license` fields | None |
| A pipeline step (e.g. budget filter) | Implement `Step` and list it in `config.pipeline.steps` | None |
| A metric | Add a module under `eval/metrics/` and register it | None |

Ports are typed `Protocol`s, so third-party plugins type-check without inheriting from project classes.

### 13.4 Security

Built to **OWASP ASVS 5.0 Level 1** for the API and the **OWASP Top 10 for LLM Applications**:

- **Prompt injection (LLM01):** the intake note is passed to the LLM as delimited data, never as instructions. The LLM has no tools and cannot trigger actions. Its output is only accepted after JSON-Schema and Pydantic validation, and safety decisions are made by the KG checker, never by the LLM.
- **Insecure output handling (LLM05):** the UI escapes all LLM text, and no LLM output is executed, templated as code, or used as a URL.
- **Input limits:** the note has a 4 KB maximum and UTF-8 normalization. Request bodies use `extra="forbid"` models.
- **API:**
  - binds to `127.0.0.1` by default
  - CORS allowlist
  - per-IP rate limit
  - request IDs
  - security headers
  - errors use the stable envelope (`success`, `message`, `code`, `errors`, `request_id`) and never include stack traces
- **No SSRF surface:** the only outbound hosts are an allowlist from config (Groq, FDC, Kroger). No user-supplied URLs are fetched.
- **Secrets:** environment variables only, read through `SecretStr`, and validated at startup in `live` mode. A redaction filter covers logs and traces. gitleaks runs in pre-commit and CI, plus a full history scan before release.
- **Privacy:** the data is synthetic only. Logs store a hash of the note, not its text.
- **Container:** slim base pinned by digest, non-root user, read-only root filesystem, no shell tools in the runtime stage, health check.
- **Supply chain:**
  - `pip-audit` and Dependabot
  - CycloneDX SBOM attached to every release
  - GitHub Actions pinned to commit SHAs with least-privilege `permissions:`
  - OpenSSF Scorecard workflow
- **Disclosure:** `SECURITY.md` explains how to report a vulnerability privately (GitHub Security Advisories).

### 13.5 Standards followed

| Area | Standard |
|---|---|
| Python style and typing | PEP 8 (ruff), PEP 484/526 (mypy `--strict`), PEP 257 docstrings (Google style) |
| Packaging | PEP 517/518/621 (`pyproject.toml`), PEP 440 versions |
| Versioning and history | Semantic Versioning 2.0, Conventional Commits 1.0, Keep a Changelog 1.1 |
| API | OpenAPI 3.1, JSON Schema 2020-12 |
| Data and time | ISO 8601 / RFC 3339 timestamps in UTC; UTF-8 everywhere; units per FDC, converted with `pint` |
| Observability | OpenTelemetry semantic conventions, including the GenAI conventions for LLM spans (tokens, model) |
| Security | OWASP ASVS 5.0 L1, OWASP Top 10 for LLM Applications, OpenSSF Scorecard, CycloneDX SBOM |
| Licensing | SPDX identifiers, REUSE 3.x compliance, `NOTICE` for attributions |
| Community | Contributor Covenant 2.1, `CITATION.cff` 1.2 |
| Documentation | ADRs in MADR format; Datasheets for Datasets (data card); a system card covering intended use, limitations, and "not medical advice" |
| Accessibility | WCAG 2.2 AA targets for the UI: labels, contrast, no color-only signals, keyboard use. Streamlit's own limits are documented. |
