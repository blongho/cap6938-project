# Architecture decision records

> **Decision log.** Entries are immutable once their change lands. A reversal is a new ADR
> that references the one it supersedes. Format: [MADR 4](https://adr.github.io/madr/).

ADR-001 to ADR-008 were decided with the plan and are recorded in
[IMPLEMENTATION_PLAN.md §11](../IMPLEMENTATION_PLAN.md#11-decisions-recorded). Later decisions
each have a file here.

| ADR | Title | Status | Date |
|---|---|---|---|
| 001–008 | See implementation plan §11 (ADR-004 superseded by 014) | Accepted | 2026-10-17 |
| [009](009-vocabulary-codegen.md) | Generate the allergen and diet vocabularies from the KG YAML at build time | Accepted | 2026-10-17 |
| [010](010-middleware-interceptors.md) | Middleware as call interceptors composed in a fixed order | Accepted | 2026-10-17 |
| [011](011-layered-configuration.md) | Layered YAML configuration with environment overrides and env-only secrets | Accepted | 2026-10-17 |
| [012](012-documentation-license.md) | License documentation under CC BY 4.0 and generated contracts under MIT | Proposed | 2026-10-17 |
| [013](013-step-1-dependencies.md) | Dependency set for the repository skeleton | Accepted | 2026-10-17 |
| [014](014-kroger-replaces-instacart.md) | Kroger replaces Instacart behind a store-neutral commerce port (supersedes ADR-004) | Accepted (port methods and fixture shape refined by 027) | 2026-10-18 |
| [015](015-knowledge-graph-v1.md) | Knowledge-graph v1 structure and modelling rules | Proposed | 2026-10-18 |
| [016](016-certifi-license-exception.md) | Allow certifi (MPL-2.0) as the one named runtime license exception | Accepted | 2026-10-18 |
| [017](017-offline-embeddings.md) | Offline embeddings from committed recipe vectors and replayed query vectors | Accepted (PyTorch and per-request query caching superseded by 026) | 2026-10-18 |
| [018](018-groq-models.md) | Groq models for parsing and explanation: gpt-oss-20b and gpt-oss-120b | Accepted | 2026-10-18 |
| [019](019-live-default-offline-fallback.md) | Live services by default, with the offline demo as the fallback | Accepted | 2026-10-19 |
| [020](020-intake-parsing.md) | Intake parsing: the model reads the note's words, the knowledge graph decides | Accepted | 2026-10-19 |
| [021](021-project-written-recipes.md) | Project-written recipes, authored as YAML and checked against the knowledge graph | Accepted | 2026-10-19 |
| [022](022-kroger-terms.md) | What Kroger's API terms require of the commerce step | Accepted | 2026-10-19 |
| [023](023-archive-evaluation-library.md) | A second, external recipe library from open-recipe-archive, used only for evaluation | Accepted | 2026-10-19 |
| [024](024-conversational-revision-agent.md) | A conversational revision agent that edits the plan through typed actions | Accepted (action set fixed by 031) | 2026-10-19 |
| [025](025-committed-nutrient-table.md) | Nutrition from a committed ingredient table, built from recorded FoodData Central data | Accepted | 2026-10-19 |
| [026](026-fastembed-precomputed-queries.md) | fastembed (ONNX) instead of PyTorch, and every planning query embedded ahead of time | Accepted | 2026-10-19 |
| [027](027-store-search-port-and-shared-matcher.md) | Stores only search; one matcher picks products; offline mode replays invented products | Accepted | 2026-10-19 |
| [028](028-shopping-list-units.md) | Shopping-list units from a small project table, rounded up by how people buy | Accepted | 2026-10-19 |
| [029](029-streamlit-demo-packaging.md) | The Streamlit demo in its own dependency group and image, with nothing phoning home | Accepted | 2026-10-19 |
| [030](030-plan-outcomes-before-repair.md) | Day-level portion balancing, and no week outside tolerance is ever `ok` | Accepted (the no-repair rule superseded by 033) | 2026-10-19 |
| [031](031-revision-action-set.md) | The revision agent's action set, fixed by the scripted conversations | Accepted | 2026-10-19 |
| [032](032-preferences-and-precomputed-reranker.md) | Client preferences, and a reranker whose cross-encoder scores are precomputed | Accepted | 2026-10-19 |
| [033](033-conflict-detection-and-repair.md) | Conflict detection before planning, and a repair loop before `infeasible` | Accepted | 2026-10-19 |
| [034](034-revision-agent-runtime.md) | How the revision agent runs: a flat decision schema, tools that re-plan, sessions in memory | Accepted | 2026-10-19 |
| [035](035-buy-as-names-and-pantry.md) | Buy-as names for foods sold in several forms, and a pantry section on the shopping list | Accepted | 2026-10-19 |
| [036](036-store-prices-and-weekly-cost.md) | Store prices and an estimated weekly cost, at one configured store | Accepted | 2026-10-19 |
| [037](037-parallel-store-searches-and-match-reuse.md) | Parallel store searches, and reusing a session's matches for unchanged items | Accepted | 2026-10-19 |
| [038](038-recipe-and-product-alternatives.md) | Recipe and product alternatives the dietitian can pick | Accepted | 2026-10-20 |
| [039](039-archive-import-details.md) | How the archive library is imported: data-driven rules, historical synonyms only for the import, names that fail closed | Accepted | 2026-10-20 |
| [040](040-knowledge-graph-v2.md) | Knowledge graph v2: 472 ingredients from the archive's gaps and hidden-allergen foods, fail-closed modelling rules, no embedding fallback | Accepted | 2026-10-20 |
| [041](041-grounded-plan-explanations.md) | Grounded plan explanations: on demand, facts built by code with comparisons made, a post-check on citations and numbers | Accepted | 2026-10-20 |
| [042](042-meals-per-day-and-answers.md) | Meals a client does not eat, low energy targets, larger flagged portions for a whole day in one meal, and answers to questions added after the note | Accepted | 2026-10-20 |
| [043](043-amounts-from-the-method.md) | Archive amounts read from the method under a strict rule; 28 of 30 right on a held-out sample | Accepted | 2026-10-20 |
| [044](044-vegetable-oil-is-soybean-oil.md) | Vegetable oil is soybean oil; canola and sunflower oil are separate | Accepted | 2026-10-20 |
| [045](045-fault-scenario-and-forced-settings.md) | The fault scenario: scripted faults, offline faults in front of the fixtures, and a toggle that outranks the environment | Accepted | 2026-10-20 |
| [046](046-evaluation-harness.md) | The evaluation harness, the A0 baseline scored by the same checker and verifier against gold, and the simulated reviewer | Accepted | 2026-10-20 |
