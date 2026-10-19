# NutriCart — Revised Project Plan

**Longho Bernard · CAP 6938: AI Knowledge Systems (Agent Track) · Revised 2026-10-17**

## 1. Summary

NutriCart is an AI agent for dietitians. Given a free-text client intake note, it returns a weekly meal plan that is checked against the client's allergens, diet, and exclusions, verified against USDA nutrient data, and turned into a shopping list matched to real grocery products through the Kroger API.

The revision responds to two inputs:

- **Instructor feedback:** *"If it is just prompting an LLM in the end, this may get a lower score."*
- **Course requirement:** the project must be demo-able.

## 2. What changed from the proposal

| Area | Proposal | Revised plan |
|---|---|---|
| Meal planning | LLM proposes recipes; rule checker rejects violations | Dense retrieval over a local recipe library → reranking → knowledge-graph constraint check → portion scaling. **The LLM does not choose recipes.** |
| Safety checking | Rule-based keyword checker | **Allergen/diet knowledge graph** with reasoning over derived ingredients (whey → milk, tahini → sesame, fish sauce → fish) |
| Ingredient → USDA matching | Unspecified lookup | **Entity linking** with dense embeddings + lexical match, evaluated on 200 gold IDs |
| Explanation | None | **RAG**: the plan rationale cites retrieved recipe and nutrient facts |
| LLM role | Parser + planner | Parser, ambiguity/conflict detection, grounded explanation, and a revision agent that turns the dietitian's requests into typed edits. It never selects recipes or decides safety (ADR-024). |
| Grocery action | Live Instacart integration is a milestone | Instacart closed new API applications (no waitlist, as of Oct 2026), so it is dropped. **Kroger** provides product matching through its free public API, and adding to a cart by OAuth is optional. Offline mode replays hand-written Kroger-shaped fixtures. A CSV/printable export is always available. |
| Comparisons | 3 | 8 ablations, each isolating one course concept |
| Demo | Minimal web UI at the end | Thin end-to-end demo by **Nov 1**, with a visible reasoning trace |
| Plan revision | None | **Conversational revision loop:** NutriCart proposes, the client reacts, and the dietitian revises through recipe-card buttons or conversation, then approves. Every edit re-runs the checks (ADR-024). |

## 3. Mapping to the course

| Course topic | Where it appears | Evidence reported |
|---|---|---|
| Dense knowledge representation | Recipe embeddings; ingredient → FDC entity linking | Linking accuracy@1/@5 |
| Knowledge graphs | Ingredient–allergen–diet KG | Hidden-allergen recall/precision |
| Symbolic & neuro-symbolic reasoning | LLM parses language; symbolic KG reasoner enforces hard constraints; repair loop | Violation rate: LLM-only vs. full system |
| Retrieval & reranking | Dense recipe retrieval + profile-aware reranker | Recall@k, nDCG@10 |
| RAG | Grounded plan explanation; cited answers to "why this recipe?" | Claim-level groundedness |
| Recommendation systems | Constrained recipe recommendation with diversity (MMR); relevance feedback from the dietitian's rejections | Satisfaction, diversity, coverage; actions to approval with and without feedback (A7) |
| AI agents | Revision agent choosing typed actions over the pipeline's tools in response to their results; ask-or-act policy; bounded repair loop, fault recovery, grocery action (Kroger product match / cart) | Final-state success on scripted conversations, pass^k, actions to approval, single-step vs agent loop (A6), recovery rate, cost, latency |

Out of scope: KGE/GNN training and knowledge editing. An optional precomputed "safe substitution" suggestion may be shown if time allows.

## 4. System design

```text
Intake note
  → [LLM] Intake parser → validated ClientProfile (or clarification request)
  → [KG] Constraint compiler → forbidden ingredient set + diet rules
  → [Dense] Recipe retrieval (per meal slot)
  → [Symbolic] KG constraint check (hard filter, with reasons)
  → [Rerank] Profile-aware reranker + MMR diversity → weekly selection
  → [Numeric] Portion scaling to energy targets
  → [Dense+lexical] FDC entity linker → nutrition verifier (±10%)
        ↳ fail → repair: swap worst recipe, ≤ 2 rounds → else report infeasible
  → Shopping-list builder (units, scaling, merge)
  → Kroger adapter (replayed offline) → store-matched list (+ optional cart) · CSV/print export
  → [RAG] Grounded explanation
```

**Revision loop (ADR-024).** The dietitian reviews the proposal, relaying the client's feedback. Recipe cards offer approve, swap and remove-ingredient, and a chat accepts anything else. The **[LLM] revision agent** turns a request into typed actions over the steps above, reads each tool's result, and decides the next action. The affected steps re-run, and a new plan version shows what changed. Tightening applies at once. Loosening a restriction waits for the dietitian's confirmation. The dietitian approves the whole plan once, with NutriCart flagging the few recipes worth a second look.

Every step writes a trace span: latency, tokens, cost, status, and error code.

## 5. Data and benchmark

- **Recipe libraries:** recipes with structured ingredients and quantities. Because the repository will be public, **only sources that allow redistribution are eligible**. Datasets restricted to research use (for example Food.com or RecipeNLG) are not committed. There are two libraries:
  - **Project library:** recipes written for this project, used for the demo, the tests and tuning (ADR-021).
  - **Archive library:** recipes imported by a fixed rule from open-recipe-archive at a pinned commit (Unlicense, public-domain cookbooks). It is used only for evaluation, so results also hold on recipes the project did not write (ADR-023).
- **Knowledge graph:** about 400 ingredient nodes, 9 allergen classes (the 8 majors + sesame), and 6 diets, with `isA`, `derivedFrom`, `containsAllergen`, and `violatesDiet` relations.
- **Intake benchmark:** 120 synthetic notes (6 diets, 8 major allergens, 1–4 servings, 1,400–2,800 kcal/day), including 20 adversarial notes. They are split into a 40-note dev set and an 80-note test set.
- **Gold annotations:**
  - 30 profiles and shopping lists
  - 200 ingredient → FDC IDs
  - a 60-item hidden-allergen set
  - graded recipe relevance (top-20 pools) for 30 notes

All data is synthetic. No real client information is used.

## 6. Evaluation

**Component metrics**

- Parser: field-level precision/recall/F1
- KG checker: hidden-allergen precision/recall
- Retrieval: Recall@20, nDCG@10
- Linker: accuracy@1/@5
- Verifier: share of plans within ±10% of energy and macro targets; repair success rate
- List builder: item F1; quantity accuracy within 5%
- Commerce (Kroger): API success rate; product-match rate (manual audit, n = 30)
- Revision agent: final-state success on 30 scripted conversations; actions to approval with a simulated reviewer; ask-or-act and scope accuracy; loosening without confirmation (must be 0)

Every metric is reported on both recipe libraries (§5).

**End-to-end metrics**

- Task success: zero violations, nutrition within tolerance, and a complete shopping list (every item matched to a product, or flagged unmatched)
- Cost per plan (tokens and US$)
- Latency (p50/p95)
- pass^k with k = 5
- Recovery rate under injected faults (timeouts, HTTP 429/5xx, malformed LLM output)
- A taxonomy of 30 sampled failures

**Ablations**

| ID | Configuration | Question answered |
|---|---|---|
| A0 | Single-prompt LLM, no tools | Is the system more than prompting? |
| A1 | Full NutriCart | Reference |
| A2 | KG reasoner → keyword checker | Value of the knowledge graph |
| A3 | No reranker (dense order only) | Value of reranking |
| A4 | No nutrition verifier / repair | Value of grounding in FDC |
| A5 | Small vs. large LLM for parser + explanation | Cost–quality trade-off |
| A6 | Single-step edits: one LLM call per request, no tool results fed back | Value of the agent loop |
| A7 | No relevance feedback from rejections | Value of learning from the dietitian's edits |

## 7. Demo plan

The UI is a single page. It shows the input note, the parsed profile, retrieved and rejected recipes (with the KG reason for each rejection), nutrient totals against targets, repair rounds, the store-matched shopping list, and a trace panel. From M3′ it adds recipe cards with approve, swap and remove-ingredient, and a chat for revision requests (ADR-024).

| Scenario | What the audience sees |
|---|---|
| 1. Typical note | Full plan + matched shopping list in about 15 s (offline: replayed Kroger fixtures; live: Kroger API) |
| 2. Hidden allergen (milk allergy, recipe with whey) | LLM-only baseline includes it; NutriCart rejects it, citing the KG path |
| 3. Conflicting constraints | The system detects infeasibility and asks a clarifying question instead of producing a bad plan |
| 4. Fault toggle | Injected 429 / malformed output → visible retry and recovery |
| 5. Revision conversation | "She hates salmon, and make Tuesday lighter." The affected dinners are re-planned, and the list and nutrition update, all re-checked. The agent notices the week now runs low and asks how to rebalance. "She can have peanuts now" waits for the dietitian's confirmation. |

The demo uses the live services when their keys are set and falls back to the offline demo otherwise, or when a call fails after its retries (ADR-019). The recipe index and KG are local, and FDC and LLM responses for the scripted scenarios are committed. A backup screen recording is made before the presentation.

## 8. Milestones

| Dates | Milestone | Exit criteria |
|---|---|---|
| Oct 18 | **Checkpoint** | Revised plan, implementation plan, repo skeleton with schemas |
| Oct 18–Nov 1 | **M2′ Thin end-to-end** | Every component exists in a basic form; the demo runs scenario 1 on replayed Kroger fixtures; tracing works |
| Nov 2–15 | **M3′ Knowledge components** | KG v1 + reasoner, reranker, FDC linker, repair loop, RAG explanation, revision agent with review cards; scenarios 2–3 and 5 work; component metrics on the dev set |
| Nov 16–29 | **M4′ Evaluation** | Test-set runs, ablations A0–A7, fault injection, failure taxonomy; Kroger product matching + product-match audit |
| Nov 30–Dec 6 | **M5′ Delivery** | Demo polish, backup video, final report, presentation; repository ready for public release (README, data card, license check, fresh-clone test) |

## 9. Risks

| Risk | Mitigation |
|---|---|
| Instacart closed API applications (**occurred**) | Switched to the Kroger API; the commerce port keeps the store swappable |
| Kroger registration or terms change | Mock stays the default; product-match evaluation falls back to hand-labelled fixtures |
| Recipe licensing or data quality | Choose a redistributable source by Oct 20; fall back to about 150 recipes written for the project |
| Secret leaked in the public repository | `.env` gitignored; secret scanning in pre-commit and CI; recorded API responses scrubbed of keys |
| Output mistaken for medical advice | Clear disclaimer in the README and the UI: research prototype, synthetic data, not for clinical use |
| KG coverage gaps | Grow the KG from benchmark failures; report coverage honestly |
| API rate limits or outages during demo | Offline cache mode; backup video |
| Scope creep | KGE/GNN and Kroger cart (OAuth) are explicitly optional |

## 10. Open-source release

The project will be released as open source. This affects data choices, repository hygiene, and the deliverables.

**Licensing (proposed)**

| Asset | License | Notes |
|---|---|---|
| Code | MIT | Simple and permissive. Apache-2.0 is the alternative if an explicit patent grant is wanted. |
| Benchmark, KG, and project-written recipes | CC BY 4.0 | All synthetic; no personal data |
| USDA FoodData Central data and cached responses | U.S. public domain | Can be committed. Citing USDA in `NOTICE` is good practice. |
| Third-party recipes | The source's own license | Committed only if redistribution is allowed. The archive library (open-recipe-archive, Unlicense over public-domain books) is committed with per-recipe provenance (ADR-023). |
| Kroger API credentials, responses, and marks | Kroger developer terms | Never committed: the terms forbid permanent copies and redistribution of responses, and embedding credentials in open-source projects (ADR-022). Credentials and OAuth tokens stay on the user's machine. Offline fixtures are written by hand. No Kroger logos, and no claim of endorsement. |
| LLM (gpt-oss via Groq) | Apache License 2.0 (open weights) | Weights are not redistributed. Recorded replies are committed as replay fixtures and listed in `NOTICE`. Groq retired the Llama models first planned here (ADR-018). |
| Embedding and reranker models | Their own model-card licenses | Downloaded at runtime, not committed. Each license is listed in `NOTICE`. |

**Repository requirements**

- `README` with a quick start, an architecture diagram, demo instructions, results, and limitations
- `LICENSE`, `NOTICE` (third-party attributions), `CITATION.cff`, `CONTRIBUTING`, `SECURITY`, and `CODE_OF_CONDUCT`
- A data card for the benchmark and the KG: how they were built, what they cover, and their known gaps
- A disclaimer stating that NutriCart is a research prototype and not a medical device
- **The demo must run from a fresh clone with no API keys** (offline mode, with mocks and committed caches), so anyone can reproduce it
- Evaluation results can be reproduced with one command from the committed caches
- No secrets anywhere in the git history; secret scanning in CI

**Academic integrity:** check the course policy on publishing before grading. If it is unclear, keep the repository private until grades are released and make it public afterwards.

## 11. Engineering quality

Full detail is in `IMPLEMENTATION_PLAN.md` §13.

- **Reproducible on any device:**
  - runs on Linux, macOS, or Windows natively (`uv`), in Docker (multi-arch), or in a Dev Container
  - no API keys or GPU needed by default
  - pinned dependencies, models, and prompts
  - every reported number comes with a run manifest and can be replayed exactly
- **DRY:** each fact has one source of truth. The Pydantic models drive the LLM schemas and the API; the KG YAML drives the allergen and diet enums; the base config drives the ablations; shared middleware handles retry, cache, faults, and tracing.
- **Extendible:** a ports-and-adapters design. New LLM providers, stores, pipeline steps, diets, and metrics plug in through configuration and entry points.
- **Secure:** OWASP ASVS L1 and the OWASP Top 10 for LLM Applications. The LLM has no tools and no authority over safety decisions. The project also has secret scanning, an SBOM, dependency auditing, and a hardened non-root container.
- **Standards:** PEP 8/484/621, SemVer, Conventional Commits, OpenAPI 3.1, OpenTelemetry, REUSE/SPDX, WCAG 2.2 AA (UI), MADR ADRs, and a data card.
