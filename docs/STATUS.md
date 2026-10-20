# Implementation status

> **Status document. This is the only document that says what is built.** Plans describe
> intent. ADRs record decisions. Update this page in the same change as the code.

Status words:

- **Done** means the build-order acceptance criterion was met and the evidence below was run.
- **Partial** means the code exists but part of the criterion is unverified or missing. The
  row says which part.
- **Not started** means no code exists yet.

Last updated: 2026-10-19.

| # | Build-order task (plan §10) | Status | Evidence / what is missing |
|---|---|---|---|
| 1 | Repo skeleton | Done | CI is green on Ubuntu, macOS and Windows for commit `a6f63c1` (`.github/workflows/ci.yml`), as reported by the author. CI runs lint, types, tests and a generated-file drift check on each OS; the secret scan, vulnerability audit, license allowlist and REUSE; and a job that starts the API with `docker compose up` and probes it. Locally, `uv run nox -s lint types tests` (535 tests) and `uv run nox -s security` pass, and `docker compose up` comes up healthy. |
| 2 | Recipe source and 150+ normalized recipes | Done | 163 project-written recipes (CC BY 4.0, ADR-021) in `data/recipes/project/*.yaml`, normalized by codegen into `data/recipes/recipes.jsonl`, which validates against the `Recipe` model (`tests/unit/test_recipe_library.py`, run on macOS). Every ingredient resolves to a knowledge-graph node. Every restrictive diet and allergen leaves at least 10 compliant recipes per main meal and 8 snacks, checked with the reasoner. Every recipe's energy per serving is in its meal type's range (step 6). **Pending:** the author's spot-check of a sample. |
| 3 | KG v1 and reasoner | Done | 230 ingredients, 9 allergen classes and 6 diets (`data/kg/*.yaml`, ADR-015). There is a validating loader (`kg/loader.py`), a reasoner implementing `Checker` (`kg/reasoner.py`) and a Turtle export (`data/kg/kg.ttl`). The closure tests pass on macOS (`tests/unit/test_kg_reasoner.py`, `tests/unit/test_kg_loader.py`, 81 tests, including a property test against graph reachability). The reasoner is not yet called by a pipeline; that happens in step 5. |
| 4 | Parser, MockLLM, Groq adapter, cache | Done | The 10 dev notes parse offline from committed fixtures, and each equals its gold profile (`tests/integration/test_intake_offline.py`, run on macOS). The fixtures were recorded live from Groq with `uv run nox -s record -- --split dev`. The live path was also checked from the container. The parser, profile mapping, Groq adapter, fixture stores and fallback have unit tests: 535 tests in total pass (`uv run nox -s lint types tests`). The scripted test double is `ScriptedLLM` (`tests/support.py`). The parser is not yet called by a pipeline; that happens in step 5. |
| 5 | Retrieval, KG filter, selector, portions | Done | Scenario 1 (`dev-001`: a family of four, 1,800 kcal, no spinach) produces a 21-meal week offline from committed data only, with no repeated recipe, no violation in the final re-check, and a trace span per step (`tests/integration/test_plan_offline.py`). A Hypothesis property checks that no proposed week, for any diet and up to three allergens, contains a forbidden ingredient (`tests/unit/test_planner.py`). The recipe index holds 163 recipe vectors and 24 diet and meal-slot query vectors (ADR-026). The Docker image plans scenario 1 offline on a read-only filesystem and contains no model runtime. `uv run nox -s lint types tests` and `uv run nox -s security` pass on macOS. Step 7 closed the known gap of a day missing its energy target when meals hit the 2-serving cap. Portions are now balanced within each day (ADR-030), and scenario 1's day 5 meets its target. |
| 6 | FDC adapter, naive linker, verifier | Done | Every ingredient the library uses, 174 in all, is linked to a FoodData Central food and weighed for each unit the recipes use. The table is `data/nutrition/ingredients.jsonl`, rebuilt by codegen from the recorded responses in `data/fixtures/nutrients.*` and drift-tested (ADR-025). The naive linker's choice stands for 115 ingredients; 59 use a reviewed override with a reason (`data/nutrition/overrides.yaml`). Every one of the 163 recipes has energy per serving within its meal type's range (`tests/unit/test_nutrition_library.py`). The verifier checks plan days and macronutrients against targets (`tests/unit/test_nutrition_verifier.py`). `uv run nox -s lint types tests` (667 tests) and `uv run nox -s security` pass on macOS. The verifier is not yet called by a pipeline; that happens in step 5. |
| 7 | List builder, Kroger adapter on hand-written fixtures, CSV export, Streamlit v1 | Done | Scenario 1 runs end to end through the demo page offline. `tests/e2e/test_demo.py` drives it with Streamlit's `AppTest`: it selects dev-001 and generates the plan, which comes back `ok` well inside the 15-second budget, with 21 meals and 75 list items, all matched to invented store products. The same flow ran in the `demo` container on a read-only filesystem (2.2 s), and the container's health check passes. `tests/integration/test_scenario_1_end_to_end.py` checks the `PlanResult`, the CSV, one trace per run, and that offline mode never calls the store. Of the 10 dev notes, 6 end `ok`, 2 `needs_clarification` and 2 `infeasible` (ADR-030). `uv run nox -s lint types tests` (846 tests) and `uv run nox -s security` pass on macOS. **Not yet verified:** the Kroger adapter against the live API. It is tested only on invented bodies in Kroger's documented shape. The app is now registered (the author, 2026-10-19); the live check and the product-match audit are step 13. CI ran the demo container job green on commit `86785c6`, as reported by the author. |
| 8 | Benchmark notes and gold annotations; scripted revision conversations | Done | All seven files in `data/benchmark/` are complete and validated (`data/benchmark/DATA_CARD.md`). They are 120 notes (40 dev, 80 test, 20 adversarial) with a gold profile each, 60 hidden-allergen cases, 200 gold FoodData Central links, 30 gold shopping lists, relevance judgments for 30 notes, and 30 scripted conversations with hidden dislikes and gold final states. `tests/unit/test_benchmark_annotations.py` checks counts, splits, coverage, references between files, consistency with the knowledge graph and recipes, and that every gold list still matches the recipes. The scripts fixed the agent's action set (ADR-031). All 40 dev notes have recorded parses (`nox -s record -- --split dev`), and 38 parse exactly to gold. The two misses stay as strict-xfail regression cases (`tests/integration/test_intake_offline.py`), and a bracket-handling gap found on dev-013 is fixed. `uv run nox -s lint types tests` (928 passed, 2 expected failures) and `uv run nox -s security` pass on macOS. **Pending:** the author's review of the AI-assisted annotations; the data card says how to report it. Test-split parses are deliberately not recorded until the evaluation (step 11). |
| 9 | Reranker, MMR, repair loop, conflict detection; revision agent with typed actions, plan versions, review cards, relevance feedback and attention routing | Done | Scenarios 2, 3 and 5 run offline from committed data (`tests/e2e/test_scenarios.py`, and through the demo page in `tests/e2e/test_demo.py`). **Scenario 2** rejects the whey pancakes with the path Whey → Milk → Allergen: Milk. **Scenario 3** asks whether the exclusion of legume can be relaxed instead of planning. **Scenario 5** replays the recorded script `cv-001` through the page's suggestion chips: salmon is excluded, Tuesday is lighter, Wednesday's dinner is kept, and the peanut loosening waits on its confirmation card. All four scenarios also ran in the `demo` image on a read-only filesystem. The reranker scores four signals, with cross-encoder scores precomputed by `nox -s index` (ADR-032); on the dev relevance notes nDCG@10 rose from 0.633 to 0.913. Conflict detection and repair (ADR-033) took the dev notes from 18 to 32 `ok` of 40, with 1 `infeasible`. The agent (ADR-034) has ten typed actions, tools that re-plan through the full safety chain, sessions with versions and diffs, approval-gated export, relevance feedback, a pattern question and review flags. A property test checks that no sequence of actions loosens the profile without a click or passes an unsafe week (`tests/integration/test_revision.py`). Preferences entered the profile, and the 40 dev parses were recorded again: 39 parse to gold. `uv run nox -s lint types tests` (1070 passed, 1 expected failure) and `uv run nox -s security` pass on macOS. **Not yet:** only `cv-001` is recorded, so the other dev conversations need live mode until step 11; the live agent was exercised on `cv-001` only. Revision has no API endpoints yet: the demo page and the service use it. Checking each cited claim of an answer is step 10. CI is green for commit `86785c6` on Ubuntu, macOS and Windows, including the job that starts the API and the demo with `docker compose up`, as reported by the author. |
| 10 | Linker v2 (hybrid), KG v2 (≈400 ingredients), RAG explanation; archive evaluation library imported at its pinned commit (ADR-023) | Partial | **Done: the archive import** (ADR-039). `nox -s archive` reads the 12 English collections of open-recipe-archive at commit `ae3bd2c`, checks them against `data/recipes/archive/manifest.json`, and writes `recipes.jsonl` and `report.json`. **Done: knowledge graph v2** (ADR-040): 472 ingredients in `data/kg/ingredients.yaml` (240 new, 164 of them related to another node), fail-closed modelling rules for ambiguous foods, 23 historical synonyms; the archive's name parser fails closed on adjectives such as "buttered". Missing amounts are read from the method under a strict rule (ADR-043; 28 of 30 right on a held-out sample). Vegetable oil is soybean oil (ADR-044). Re-imported: 19,491 read, 50 kept; rule 1 dropped 14,874, rule 2 1,754, rule 3 1,843, rule 4 970 (`data/recipes/archive/DATA_CARD.md`). **Done: grounded plan explanations** (ADR-041): `src/nutricart/explain/rag.py`, `service.explain`, the demo's Explanation tab, `nox -s record -- explanations`; the demo scenarios' first plans replay offline. Tests: `tests/unit/test_archive_import.py`, `tests/unit/test_kg_loader.py`, `tests/unit/test_kg_reasoner.py`, `tests/unit/test_recipe_library.py`, `tests/unit/test_explain.py`, `tests/integration/test_revision.py`, `tests/e2e/test_demo.py`. **Missing:** linker v2, a nutrient table covering archive ingredients (most of rule 4), dev metrics on both libraries, the archive's vectors, the manual groundedness labels. |
| 11–15 | Fault injector and evaluation onward | Not started | |

## Built after step 9

| Area | Where | Tests |
|---|---|---|
| Elapsed time and live pipeline stages while the demo plans or revises, the final time in the headline; a log line per run and turn with its duration | `src/nutricart/interfaces/ui/streamlit_app.py`, `src/nutricart/service.py`, `src/nutricart/interfaces/ui/__main__.py` | `tests/e2e/test_demo.py`, `tests/integration/test_scenario_1_end_to_end.py`, `tests/integration/test_revision.py` |
| Buy-as names for foods sold in several forms, Needed and Buy columns, and a pantry section in the list and CSV (ADR-035) | `data/kg/ingredients.yaml`, `src/nutricart/kg/loader.py`, `src/nutricart/shopping/builder.py`, `src/nutricart/shopping/export.py`, `data/commerce/products.yaml`, `config/base.yaml` | `tests/unit/test_kg_loader.py`, `tests/unit/test_product_match.py`, `tests/unit/test_shopping_list.py`, `tests/unit/test_shopping_export.py`, `tests/e2e/test_demo.py` |
| Store prices and an estimated weekly cost at the configured store, whose name the demo shows (ADR-036). Checked live once on dev-001: 74 of 81 items priced | `src/nutricart/adapters/commerce/kroger.py`, `src/nutricart/shopping/match.py`, `src/nutricart/shopping/catalogue.py`, `data/commerce/products.yaml`, `src/nutricart/interfaces/ui/streamlit_app.py` | `tests/unit/test_kroger_adapter.py`, `tests/unit/test_product_match.py`, `tests/unit/test_shopping_export.py`, `tests/e2e/test_demo.py` |
| Parallel store searches and reuse of a session's matches (ADR-037). Live on dev-001: a plan in 8.1 s instead of 79 s, a swap in 1.5 s | `src/nutricart/shopping/match.py`, `src/nutricart/pipeline.py`, `src/nutricart/service.py`, `config/base.yaml` | `tests/unit/test_product_match.py`, `tests/integration/test_scenario_1_end_to_end.py` |
| Recipe alternatives with their ranking reasons, picked through a swap with `recipe_id`; runner-up store products, chosen as a new version (ADR-038) | `src/nutricart/service.py`, `src/nutricart/agent/tools.py`, `src/nutricart/shopping/match.py`, `src/nutricart/interfaces/ui/streamlit_app.py` | `tests/integration/test_revision.py`, `tests/unit/test_product_match.py`, `tests/e2e/test_demo.py` |
| Meals a client does not eat: a note's meal count makes its named meals share the whole day, or raises a question; such meals may be larger portions, flagged; a warning below 1200 kcal; labelled citations in the Explanation tab; answers to questions as a chat added after the note (ADR-042) | `src/nutricart/parser/profile.py`, `src/nutricart/nutrition/shares.py`, `src/nutricart/pipeline.py`, `src/nutricart/parser/intake.py`, `src/nutricart/service.py`, `src/nutricart/interfaces/ui/streamlit_app.py` | `tests/unit/test_profile_builder.py`, `tests/unit/test_energy_shares.py`, `tests/unit/test_pipeline.py`, `tests/integration/test_revision.py`, `tests/e2e/test_demo.py` |

## Built in step 9

| Area | Where | Tests |
|---|---|---|
| Recipe-tag vocabulary with note words, rendered by codegen; preferences in the profile (ADR-032) | `data/recipes/tags.yaml`, `src/nutricart/recipes/tags.py`, `src/nutricart/parser/profile.py` | `tests/unit/test_profile_builder.py`, `tests/unit/test_benchmark_annotations.py` |
| Preference queries and precomputed cross-encoder scores in the index | `src/nutricart/retrieval/index.py`, `src/nutricart/adapters/embeddings/fastembed.py`, `data/index/` | `tests/unit/test_recipe_index.py`, `tests/unit/test_fastembed_adapter.py` |
| Dense retrieval with preferences and Rocchio feedback; the four-signal reranker | `src/nutricart/retrieval/dense.py`, `src/nutricart/retrieval/rerank.py` | `tests/unit/test_rerank.py` |
| Conflict detection with relaxation questions; the legume family node (ADR-033) | `src/nutricart/planner/feasibility.py`, `data/kg/ingredients.yaml` | `tests/unit/test_feasibility.py`, `tests/e2e/test_scenarios.py` |
| The repair loop | `src/nutricart/planner/repair.py` | `tests/unit/test_repair.py` |
| The planner with revision edits: fixed, locked, skipped and wished meals, shifts, variants | `src/nutricart/planner/propose.py`, `src/nutricart/planner/selector.py`, `src/nutricart/planner/portions.py` | `tests/unit/test_planner.py`, including a property test over random edits |
| The revision agent: typed actions, loop, tools, sessions, feedback, attention (ADR-034) | `src/nutricart/agent/`, `src/nutricart/prompts/agent_*.j2` | `tests/unit/test_agent_parts.py`, `tests/integration/test_revision.py` |
| Revision use cases in the service | `src/nutricart/service.py` | `tests/integration/test_revision.py`, `tests/e2e/test_scenarios.py` |
| Review and Versions tabs, chat with suggestion chips, confirmation cards, approval | `src/nutricart/interfaces/ui/streamlit_app.py` | `tests/e2e/test_demo.py` |
| Demo scenarios and their recorded parses and conversation | `data/demo/scenarios.yaml`, `src/nutricart/scenarios.py`, `src/nutricart/record.py`, `data/fixtures/llm.complete/` | `tests/unit/test_scenarios.py`, `tests/e2e/test_scenarios.py` |

## Built in step 2

| Area | Where | Tests |
|---|---|---|
| Recipe sources: one YAML file per meal type, with source and license per file | `data/recipes/project/` | `tests/unit/test_recipe_library.py` |
| Source schema, normalization through the KG, license allowlist | `src/nutricart/recipes/` | `tests/unit/test_recipe_library.py` |
| Generated `recipes.jsonl`, drift-tested | `src/nutricart/codegen.py`, `data/recipes/recipes.jsonl` | `tests/unit/test_recipe_library.py`, `tests/unit/test_codegen.py` |

## Built in step 8

| Area | Where | Tests |
|---|---|---|
| Notes and gold profiles (120; 40 dev, 80 test, 20 adversarial) | `data/benchmark/notes.jsonl`, `data/benchmark/gold_profiles.jsonl` | `tests/unit/test_benchmark_annotations.py`, `tests/integration/test_intake_offline.py` |
| Hidden-allergen cases (60, 18 negatives) | `data/benchmark/hidden_allergens.jsonl` | `tests/unit/test_benchmark_annotations.py` |
| Gold FoodData Central links (200, every library ingredient) | `data/benchmark/gold_fdc.jsonl` | `tests/unit/test_benchmark_annotations.py` |
| Gold shopping lists over fixed weeks (30) | `data/benchmark/gold_lists.jsonl` | `tests/unit/test_benchmark_annotations.py`, including a drift check against the recipes |
| Complete 0–3 relevance judgments (30 notes) | `data/benchmark/relevance.jsonl` | `tests/unit/test_benchmark_annotations.py` |
| Scripted revision conversations (30) and the final action set (ADR-031) | `data/benchmark/conversations.jsonl` | `tests/unit/test_benchmark.py`, `tests/unit/test_benchmark_annotations.py` |
| Schemas and loaders for every benchmark file | `src/nutricart/domain/models.py`, `src/nutricart/benchmark.py` | `tests/unit/test_benchmark.py` |
| Recorded parses for all 40 dev notes | `data/fixtures/llm.complete/` | `tests/integration/test_intake_offline.py` |
| Allergy words with bracketed detail map to their allergen | `src/nutricart/parser/profile.py` | `tests/unit/test_profile_builder.py` |

## Built in step 7

| Area | Where | Tests |
|---|---|---|
| Shopping list: merge by ingredient, scale to the household, round up by how it is bought (ADR-028) | `src/nutricart/shopping/builder.py`, `src/nutricart/shopping/units.py` | `tests/unit/test_shopping_list.py`, including a property test that every ingredient is listed and never rounded down |
| CSV export: list and product ids only, safe against formulas | `src/nutricart/shopping/export.py` | `tests/unit/test_shopping_export.py` |
| Store-neutral product search port and its managed chain (ADR-027) | `src/nutricart/ports/commerce.py`, `src/nutricart/middleware/commerce.py` | `tests/unit/test_commerce_offline.py` |
| Kroger adapter: client-credentials token, product search, typed failures; `nutricart.commerce` entry point | `src/nutricart/adapters/commerce/kroger.py`, `src/nutricart/registry.py` | `tests/unit/test_kroger_adapter.py` |
| One product matcher: name score from the linker plus package-size fit | `src/nutricart/shopping/match.py`, `src/nutricart/nutrition/linker.py` | `tests/unit/test_product_match.py` |
| Invented offline products for every library ingredient, rendered by codegen into fixtures | `data/commerce/products.yaml`, `src/nutricart/shopping/catalogue.py`, `data/fixtures/commerce.search/` | `tests/unit/test_commerce_offline.py`, `tests/unit/test_codegen.py` |
| Day-level portion balancing (ADR-030) | `src/nutricart/planner/portions.py` | `tests/unit/test_planner.py` |
| The pipeline: every outcome a `PlanResult` status; store failures degrade to the list | `src/nutricart/pipeline.py`, `src/nutricart/service.py` | `tests/unit/test_pipeline.py`, `tests/integration/test_scenario_1_end_to_end.py` |
| One trace per run, and recent traces kept in memory for the demo | `src/nutricart/service.py`, `src/nutricart/observability/tracing.py` | `tests/unit/test_observability.py` |
| Streamlit demo, launcher and health check; `demo` image target and compose service (ADR-029) | `src/nutricart/interfaces/ui/`, `Dockerfile`, `compose.yaml` | `tests/e2e/test_demo.py`, `tests/integration/test_storage_and_probes.py` |

## Built in step 5

| Area | Where | Tests |
|---|---|---|
| Recipe index: recipe and query vectors, manifest, stale-index check; `nox -s index` (ADR-026) | `src/nutricart/retrieval/index.py`, `src/nutricart/adapters/embeddings/fastembed.py`, `data/index/` | `tests/unit/test_recipe_index.py`, `tests/unit/test_fastembed_adapter.py` |
| Dense retrieval per meal slot | `src/nutricart/retrieval/dense.py` | `tests/unit/test_planner.py` |
| Greedy MMR selection: no repeats, no same main protein on consecutive days | `src/nutricart/planner/selector.py` | `tests/unit/test_planner.py` |
| Portions in quarter-serving steps, clamped to 0.5–2 | `src/nutricart/planner/portions.py` | `tests/unit/test_planner.py` |
| The planner: constraints, retrieval, KG filter, selection, portions, verification and the final safety re-check | `src/nutricart/planner/propose.py`, `src/nutricart/service.py` | `tests/unit/test_planner.py`, including the property test; `tests/integration/test_plan_offline.py` |
| CLI that prints a proposed week | `src/nutricart/planner/__main__.py` | `tests/integration/test_plan_offline.py` |

## Built in step 6

| Area | Where | Tests |
|---|---|---|
| FoodData Central adapter, key in a header, registry entry (`nutricart.nutrient_sources`) | `src/nutricart/adapters/nutrients/fdc.py`, `src/nutricart/registry.py` | `tests/unit/test_fdc_adapter.py` |
| Managed nutrient port: keyed cache and fixture replay | `src/nutricart/middleware/nutrients.py`, `data/fixtures/nutrients.*` | `tests/unit/test_nutrient_port.py` |
| Naive linker (ADR-025) | `src/nutricart/nutrition/linker.py` | `tests/unit/test_nutrition_linker.py` |
| Unit-to-gram conversion from FDC portions | `src/nutricart/nutrition/units.py` | `tests/unit/test_nutrition_units.py` |
| Committed nutrient table, rebuilt by codegen; reviewed overrides | `src/nutricart/nutrition/table.py`, `data/nutrition/` | `tests/unit/test_nutrition_table.py`, `tests/unit/test_codegen.py` |
| Recipe and plan totals against targets, in `Decimal` | `src/nutricart/nutrition/verifier.py` | `tests/unit/test_nutrition_verifier.py`, including a property test |
| Plausible energy per serving for every library recipe; per-recipe report | `src/nutricart/nutrition/__main__.py` | `tests/unit/test_nutrition_library.py` |

## Built in step 4

| Area | Where | Tests |
|---|---|---|
| Live default with an offline fallback at startup and per call (ADR-019) | `src/nutricart/config.py`, `src/nutricart/middleware/fallback.py`, `compose.yaml` | `tests/unit/test_config.py`, `tests/unit/test_fixtures_and_fallback.py`, `tests/integration/test_intake_offline.py` |
| Intake parser: note limits, delimiting, strict schema, bounded re-prompt (ADR-020) | `src/nutricart/parser/intake.py`, `src/nutricart/domain/llm_schema.py`, `src/nutricart/prompts/` | `tests/unit/test_intake_parser.py`, `tests/unit/test_prompts_and_schema.py` |
| Profile mapping through the KG: synonyms, ambiguous words, unknown allergies, multiple diets | `src/nutricart/parser/profile.py`, `data/kg/diets.yaml`, `data/kg/allergens.yaml` | `tests/unit/test_profile_builder.py`, including a property test; `tests/unit/test_kg_loader.py` |
| Groq adapter, allowlisted HTTP client, provider registry | `src/nutricart/adapters/`, `src/nutricart/registry.py` | `tests/unit/test_groq_adapter.py` |
| Committed fixtures, tiered cache store, recorder | `src/nutricart/middleware/cache.py`, `src/nutricart/record.py`, `data/fixtures/` | `tests/unit/test_fixtures_and_fallback.py` |
| Benchmark seed: 10 dev notes with gold profiles | `data/benchmark/`, `src/nutricart/benchmark.py` | `tests/unit/test_benchmark.py` |
| The parse use case with step and call spans | `src/nutricart/service.py` | `tests/integration/test_intake_offline.py` |

## Built in step 1

| Area | Where | Tests |
|---|---|---|
| Layered config, env overrides, fail-fast secrets (ADR-011) | `src/nutricart/config.py`, `config/` | `tests/unit/test_config.py`, `tests/unit/test_env_example.py` |
| Domain models with the fail-closed `PlanResult` invariant | `src/nutricart/domain/models.py` | `tests/unit/test_models.py`, including the Hypothesis property |
| Typed errors with stable codes | `src/nutricart/domain/errors.py`, `docs/api/error-codes.md` | `tests/unit/test_errors.py` |
| KG vocabulary codegen (ADR-009) | `src/nutricart/codegen.py`, `src/nutricart/domain/vocabulary.py` | `tests/unit/test_codegen.py` |
| Ports | `src/nutricart/ports/` | Type-checked by mypy |
| Middleware: tracing, cache, rate limit, retry, faults (ADR-010) | `src/nutricart/middleware/` | `tests/unit/test_middleware_*.py` |
| JSON logs, JSONL traces, redaction | `src/nutricart/observability/` | `tests/unit/test_observability.py` |
| API: envelope, request ids, security headers, body and rate limits, probes | `src/nutricart/interfaces/api/`, `docs/api/openapi.json` | `tests/integration/test_api.py` |
| Container, Dev Container, CI | `Dockerfile`, `compose.yaml`, `.devcontainer/`, `.github/` | Docker verified locally. CI green on all three OSes at `a6f63c1`. The Dev Container is not yet run. |

## Built in step 3

| Area | Where | Tests |
|---|---|---|
| KG data: ingredients, allergens, diets, with cited relations | `data/kg/ingredients.yaml`, `data/kg/allergens.yaml`, `data/kg/diets.yaml` | `tests/unit/test_kg_loader.py` |
| Loader: cross-file checks, DAG and unique-name validation, name resolution | `src/nutricart/kg/loader.py` | `tests/unit/test_kg_loader.py` |
| Reasoner: closure with explainable paths, fail-closed checking | `src/nutricart/kg/reasoner.py` | `tests/unit/test_kg_reasoner.py` |
| Turtle export (generated, drift-tested) | `src/nutricart/kg/export.py`, `data/kg/kg.ttl` | `tests/unit/test_codegen.py`, `tests/unit/test_kg_loader.py` |
