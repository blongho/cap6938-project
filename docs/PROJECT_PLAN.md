# NutriCart — Revised Project Plan

**Longho Bernard · CAP 6938: AI Knowledge Systems (Agent Track) · Revised 2026-10-17**

## 1. Summary

NutriCart is an AI agent for dietitians. Given a free-text client intake note, it returns a weekly meal plan that is checked against the client's allergens, diet, and exclusions, verified against USDA nutrient data, and turned into a shoppable Instacart list.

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
| LLM role | Parser + planner | Parser, ambiguity/conflict detection, grounded explanation only |
| Instacart | Live integration is a milestone | Mock adapter is the demo default; live API if key approved |
| Comparisons | 3 | 6 ablations, each isolating one course concept |
| Demo | Minimal web UI at the end | Thin end-to-end demo by **Nov 1**, with a visible reasoning trace |

## 3. Mapping to the course

| Course topic | Where it appears | Evidence reported |
|---|---|---|
| Dense knowledge representation | Recipe embeddings; ingredient → FDC entity linking | Linking accuracy@1/@5 |
| Knowledge graphs | Ingredient–allergen–diet KG | Hidden-allergen recall/precision |
| Symbolic & neuro-symbolic reasoning | LLM parses language; symbolic KG reasoner enforces hard constraints; repair loop | Violation rate: LLM-only vs. full system |
| Retrieval & reranking | Dense recipe retrieval + profile-aware reranker | Recall@k, nDCG@10 |
| RAG | Grounded plan explanation | Claim-level groundedness |
| Recommendation systems | Constrained recipe recommendation with diversity (MMR) | Satisfaction, diversity, coverage |
| AI agents | Tool use, bounded repair loop, fault recovery, Instacart action | Task success, pass^k, recovery rate, cost, latency |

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
  → Instacart adapter (mock | live) → shoppable URL
  → [RAG] Grounded explanation
```

Every step writes a trace span: latency, tokens, cost, status, and error code.

## 5. Data and benchmark

- **Recipe library:** 300–500 recipes with structured ingredients and quantities. Because the repository will be public, **only sources that allow redistribution are eligible**: public-domain USDA recipes (checked per recipe, since some are partner-contributed) and recipes written for this project. Datasets restricted to research use (for example Food.com or RecipeNLG) may be used only through a download script, never committed to the repository.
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
- Instacart: API success rate; manual product-match audit (n = 30)

**End-to-end metrics**

- Task success: a valid link, zero violations, and nutrition within tolerance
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

## 7. Demo plan

The UI is a single page. It shows the input note, the parsed profile, retrieved and rejected recipes (with the KG reason for each rejection), nutrient totals against targets, repair rounds, the shopping list and link, and a trace panel.

| Scenario | What the audience sees |
|---|---|
| 1. Typical note | Full plan + Instacart link in about 15 s |
| 2. Hidden allergen (milk allergy, recipe with whey) | LLM-only baseline includes it; NutriCart rejects it, citing the KG path |
| 3. Conflicting constraints | The system detects infeasibility and asks a clarifying question instead of producing a bad plan |
| 4. Fault toggle | Injected 429 / malformed output → visible retry and recovery |

The demo runs offline: the recipe index and KG are local, and FDC and LLM responses are cached. A backup screen recording is made before the presentation.

## 8. Milestones

| Dates | Milestone | Exit criteria |
|---|---|---|
| Oct 18 | **Checkpoint** | Revised plan, implementation plan, repo skeleton with schemas |
| Oct 18–Nov 1 | **M2′ Thin end-to-end** | Every component exists in a basic form; the demo runs scenario 1 on mock Instacart; tracing works |
| Nov 2–15 | **M3′ Knowledge components** | KG v1 + reasoner, reranker, FDC linker, repair loop, RAG explanation; scenarios 2–3 work; component metrics on the dev set |
| Nov 16–29 | **M4′ Evaluation** | Test-set runs, ablations A0–A5, fault injection, failure taxonomy; live Instacart if approved |
| Nov 30–Dec 6 | **M5′ Delivery** | Demo polish, backup video, final report, presentation; repository ready for public release (README, data card, license check, fresh-clone test) |

## 9. Risks

| Risk | Mitigation |
|---|---|
| Instacart key not approved | Mock adapter with an identical interface; the demo shows the request payload |
| Recipe licensing or data quality | Choose a redistributable source by Oct 20; fall back to about 150 recipes written for the project |
| Secret leaked in the public repository | `.env` gitignored; secret scanning in pre-commit and CI; recorded API responses scrubbed of keys |
| Output mistaken for medical advice | Clear disclaimer in the README and the UI: research prototype, synthetic data, not for clinical use |
| KG coverage gaps | Grow the KG from benchmark failures; report coverage honestly |
| API rate limits or outages during demo | Offline cache mode; backup video |
| Scope creep | KGE/GNN and live Instacart are explicitly optional |

## 10. Open-source release

The project will be released as open source. This affects data choices, repository hygiene, and the deliverables.

**Licensing (proposed)**

| Asset | License | Notes |
|---|---|---|
| Code | MIT | Simple and permissive. Apache-2.0 is the alternative if an explicit patent grant is wanted. |
| Benchmark, KG, and project-written recipes | CC BY 4.0 | All synthetic; no personal data |
| USDA FoodData Central data and cached responses | U.S. public domain | Can be committed. Citing USDA in `NOTICE` is good practice. |
| Third-party recipes | The source's own license | Committed only if redistribution is allowed; otherwise fetched by script |
| Instacart API keys, responses, and marks | Instacart Developer Terms | Never committed. Keys are confidential under the terms, and Instacart content may not be redistributed. Mock fixtures are written by hand from the public request/response schema. No Instacart logos. |
| LLM (Llama via Groq) | Llama Community License | Weights are not redistributed, so the "Built with Llama" requirement is likely not triggered. Cached outputs may be committed. An acknowledgement in the README is a cheap precaution. |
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
