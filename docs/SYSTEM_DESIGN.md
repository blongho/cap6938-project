# NutriCart — System Design

Companion to `PROJECT_PLAN.md` and `IMPLEMENTATION_PLAN.md`. The diagrams use Mermaid and render on GitHub and in VS Code. Architecture views follow the C4 model (levels 1–3).

## 1. Design goals and constraints

| Goal | Design response |
|---|---|
| Safety cannot depend on the LLM | Symbolic KG checker and nutrition verifier gate every plan; fail closed |
| More than prompting (instructor feedback) | Retrieval, KG reasoning, reranking, entity linking, and RAG carry the work. The LLM handles language, and as the revision agent chooses typed actions over these tools. It never selects recipes or decides safety (ADR-024). |
| Demoable and reproducible on any device | Offline replay mode, no keys or GPU, Docker + `uv` lockfile, run manifests |
| Measurable at every step | Every step emits an OpenTelemetry span and has its own metric |
| Extendible | Ports and adapters, config-driven step list, entry-point registry |
| Open source | Only redistributable data committed; no Kroger keys or responses; REUSE/SPDX |

## 2. System context (C4 level 1)

```mermaid
flowchart LR
    D["Dietitian<br/>(primary user)"]
    G["Grader / researcher<br/>(evaluates, reproduces)"]
    Dev["Contributor<br/>(extends)"]

    subgraph NC["NutriCart"]
        S["Meal-plan agent<br/>UI · API · CLI · eval harness"]
    end

    LLM["LLM provider<br/>Groq · Ollama (local) · Replay"]
    FDC["USDA FoodData Central API"]
    IC["Kroger API<br/>(replayed offline)"]
    HF["Hugging Face Hub<br/>(model download at build time only)"]

    D -->|"intake note → plan + list"| S
    G -->|"runs demo / eval"| S
    Dev -->|"adds providers, KG data, steps"| S
    S -->|"parse, clarify, explain"| LLM
    S -->|"food search, nutrients"| FDC
    S -->|"match products, optional cart"| IC
    S -.->|"pinned model revisions"| HF
```

## 3. Containers (C4 level 2)

```mermaid
flowchart TB
    subgraph IF["Interfaces (thin, no business logic)"]
        UI["Streamlit demo UI<br/>:8501"]
        API["FastAPI<br/>:8000 · OpenAPI 3.1"]
        CLI["Typer CLI"]
    end

    SVC["Application service<br/>service.py"]
    PIPE["Pipeline orchestrator<br/>config-driven steps + repair loop"]
    EVAL["Evaluation harness<br/>metrics · ablations · reports"]

    subgraph DATA["Local data (versioned, checksummed)"]
        KG[("KG YAML<br/>ingredients · allergens · diets")]
        REC[("Recipe library<br/>recipes.jsonl + embeddings")]
        FIX[("Fixtures<br/>FDC + LLM replay · commerce mocks")]
        BENCH[("Benchmark<br/>notes + gold labels")]
    end

    subgraph RUNTIME["Runtime state (gitignored)"]
        CACHE[("SQLite cache")]
        TRACE[("Traces JSONL<br/>+ run manifests")]
    end

    UI --> SVC
    API --> SVC
    CLI --> SVC
    EVAL --> SVC
    SVC --> PIPE
    PIPE --> KG
    PIPE --> REC
    PIPE --> CACHE
    PIPE --> FIX
    PIPE --> TRACE
    EVAL --> BENCH
    EVAL --> TRACE
```

## 4. Components (C4 level 3): the pipeline

Every external call goes through a **port** (Protocol) and a shared **middleware** stack (§6). The tag on each step shows which course technique it uses.

```mermaid
flowchart TD
    N["Intake note<br/>(untrusted)"] --> P["1 · Intake parser<br/>[LLM + schema]"]
    P -->|"ambiguities / conflict"| CQ["Clarifying question<br/>status = needs_clarification"]
    P --> C["2 · Constraint compiler<br/>[KG closure]"]
    C --> R["3 · Recipe retriever<br/>[dense, per meal slot]"]
    R --> K["4 · KG checker<br/>[symbolic, fail closed]"]
    K -->|"rejected + kg_path"| REJ[("Rejections<br/>shown in UI")]
    K --> RR["5 · Reranker + MMR<br/>[cross-encoder + features]"]
    RR --> PS["6 · Selector + portions<br/>[recommendation + numeric]"]
    PS --> L["7 · FDC entity linker<br/>[dense + lexical]"]
    L --> V["8 · Nutrition verifier<br/>[±10% energy & macros]"]
    V -->|"fail, round < 2"| RP["Repair: swap worst slot<br/>with next safe candidate"]
    RP --> PS
    V -->|"fail, round = 2"| INF["status = infeasible<br/>+ reason"]
    V -->|"pass"| SL["9 · Shopping-list builder<br/>[units · scale · merge]"]
    SL --> IC["10 · Commerce adapter<br/>[Kroger · CSV export]"]
    IC --> OK["status = ok<br/>PlanResult"]
    OK -.->|"on request (ADR-041)"| EX["11 · Grounded explanation<br/>[RAG + citation check]"]
```

| # | Step | Port it uses | Deterministic? | Metric |
|---|---|---|---|---|
| 1 | Intake parser | `LLMProvider` | At temperature 0 with replay | Field P/R/F1 |
| 2 | Constraint compiler | — | Yes | Covered by step 4 |
| 3 | Retriever | `Retriever` | Yes | Recall@20 |
| 4 | KG checker | `Checker` | Yes | Hidden-allergen P/R |
| 5 | Reranker | `Reranker` | Yes | nDCG@10 |
| 6 | Selector and portions | — | Yes (seeded) | Diversity, coverage |
| 7 | Entity linker | `NutrientSource` | Yes with cache | Accuracy@1/@5 |
| 8 | Verifier and repair | — | Yes | Tolerance rate, repair success |
| 9 | List builder | — | Yes | Item F1, quantity accuracy |
| 10 | Commerce | `CommercePort` | Offline (invented products): yes | API success, product-match rate |
| 11 | Explanation, on request for a session's current version (ADR-041) | `LLMProvider` | At temperature 0 with replay; the demo scenarios' first plans are recorded | Claim groundedness |

### Revision loop (ADR-024)

After the first proposal, the dietitian revises the plan using the client's feedback. The steps above become the agent's tools.

```mermaid
flowchart LR
    D["Dietitian<br/>card button or message"] --> A["Revision agent<br/>[LLM, typed actions]"]
    D -->|"approve · swap · remove ingredient"| T
    A -->|"swap · remove · exclude · set energy · explain"| T["Tools<br/>retrieve · KG check · portions · verify · list"]
    T -->|"results"| A
    A -->|"relax a restriction"| CF{"Dietitian<br/>confirms?"}
    CF -- yes --> T
    CF -- no --> X["No change"]
    T --> G["Fail-closed PlanResult gate"] --> PV["New plan version<br/>+ diff + flagged recipes"]
    PV --> D
    A -->|"ask"| D
```

- Card buttons call the tools directly, without the LLM, so they work in every mode.
- Each turn runs at most a configured number of actions.
- Rejections feed back into ranking.
- Plan versions last for the session only.

## 5. Main sequence (happy path, with repair)

```mermaid
sequenceDiagram
    autonumber
    actor D as Dietitian
    participant UI as UI / API
    participant S as Service
    participant LLM as LLMProvider
    participant KG as KG reasoner
    participant RT as Retriever + Reranker
    participant NV as Linker + Verifier
    participant FDC as NutrientSource
    participant IC as CommercePort

    D->>UI: Submit intake note
    UI->>S: plan(note, mode) + request_id
    S->>LLM: parse(note as delimited data, schema)
    LLM-->>S: JSON
    S->>S: validate (Pydantic) · detect conflicts
    alt ambiguous or conflicting
        S-->>UI: needs_clarification + question
    else valid profile
        S->>KG: compile_constraints(profile)
        KG-->>S: ForbiddenSet
        S->>RT: retrieve(slot queries) → KG filter → rerank + MMR
        RT-->>S: ranked safe candidates
        S->>S: select + scale portions
        loop at most 3 verify passes (initial + 2 repairs)
            S->>NV: verify(plan)
            NV->>FDC: search / nutrients (cached)
            FDC-->>NV: FDC items
            NV-->>S: totals + deviations
            opt deviation > 10%
                S->>S: swap worst slot with next candidate
            end
        end
        S->>S: build shopping list
        loop each list item
            S->>IC: search(item name, location)
            IC-->>S: store products
        end
        S->>S: match products (name score + size fit), CSV export
        opt optional cart (build step 13)
            S->>IC: add matched items (idempotency key)
        end
        S->>LLM: explain(context = plan, totals, rejections)
        LLM-->>S: text with citations → citation check
        S-->>UI: PlanResult(ok) + trace_id
    end
    UI-->>D: Plan · rejections · nutrition · list · trace
```

## 6. Cross-cutting middleware (written once, wrapped around every adapter)

```mermaid
flowchart LR
    Call["Component call"] --> T["Tracing<br/>OTel span, tokens, cost"]
    T --> Ca["Cache<br/>SQLite / replay"]
    Ca --> RL["Rate limit<br/>token bucket"]
    RL --> Re["Retry<br/>≤3, exp. backoff + jitter,<br/>idempotent only"]
    Re --> F["Fault injector<br/>timeout · 429 · 5xx · malformed"]
    F --> A["Adapter<br/>Groq · Ollama · FDC · Kroger"]
```

The order matters:

- **Tracing is outermost**, so it records every attempt and every cache hit.
- **The cache sits before the rate limit and retry**, so a hit costs nothing.
- **Faults are injected inside the retry**, so the evaluation measures real recovery.
- **Offline with faults on, the cache moves below the fault injector**, so the committed
  fixtures stand where the live service would and demo scenario 4 recovers without a network
  (ADR-045).

## 7. Result states

```mermaid
stateDiagram-v2
    [*] --> Parsing
    Parsing --> NeedsClarification: ambiguity / conflict / ParseError
    Parsing --> Planning: valid profile
    Planning --> Verifying
    Verifying --> Repairing: deviation > 10% and round < 2
    Repairing --> Verifying
    Verifying --> Infeasible: still failing after 2 repairs, or no safe candidates
    Verifying --> Finalizing: within tolerance
    Finalizing --> OK: store-matched list (explanation on request, ADR-041)
    Finalizing --> OK: store API failed → list + CSV export, no matches (degraded)
    Parsing --> Error: external service error after retries
    Finalizing --> Error: unexpected failure
    NeedsClarification --> [*]
    Infeasible --> [*]
    OK --> [*]
    Error --> [*]
```

If the commerce adapter fails after its retries, the system **degrades gracefully**. The verified plan and shopping list are still returned with a CSV/printable export and a warning, and `commerce` is null. Safety-critical steps never degrade.

## 8. Data model

```mermaid
classDiagram
    class ClientProfile {
        servings: int
        kcal_per_day: int
        diet: Diet
        allergens: set~AllergenClass~
        exclusions: set~str~
        meal_slots: dict
        macro_targets: MacroTargets
        ambiguities: list~str~
    }
    class Recipe {
        id: str
        title: str
        meal_types: list
        servings: int
        source: str
        license: str
    }
    class IngredientLine {
        raw: str
        name: str
        quantity: Decimal
        unit: str
        kg_id: str
        fdc_id: int
    }
    class MealPlan {
        slots: list~PlannedMeal~
        totals: NutrientTotals
        deviations: dict
        repair_rounds: int
    }
    class PlannedMeal {
        slot: str
        recipe_id: str
        scale: Decimal
    }
    class Violation {
        recipe_id: str
        ingredient: str
        rule: str
        kg_path: list~str~
    }
    class ShoppingItem {
        name: str
        quantity: Decimal
        unit: str
        kg_id: str
    }
    class PlanResult {
        status: ok|needs_clarification|infeasible|error
        commerce: CommerceResult
        explanation: Explanation
        trace_id: str
    }
    Recipe "1" *-- "many" IngredientLine
    MealPlan "1" *-- "many" PlannedMeal
    PlannedMeal --> Recipe
    PlanResult --> ClientProfile
    PlanResult --> MealPlan
    PlanResult --> "many" ShoppingItem
    PlanResult --> "many" Violation
```

### Knowledge-graph schema

```mermaid
flowchart LR
    I1["Ingredient: whey"] -- derivedFrom --> I2["Ingredient: milk"]
    I3["Ingredient: ghee"] -- isA --> I4["Ingredient: butter"] -- derivedFrom --> I2
    I2 -- containsAllergen --> A1(["Allergen: milk"])
    I5["Ingredient: tahini"] -- derivedFrom --> I6["Ingredient: sesame seed"] -- containsAllergen --> A2(["Allergen: sesame"])
    I7["Ingredient: gelatin"] -- violatesDiet --> D1{{"Diet: vegetarian"}}
    I8["Ingredient: fish sauce"] -- derivedFrom --> I9["Ingredient: anchovy"] -- containsAllergen --> A3(["Allergen: fish"])
    I9 -- violatesDiet --> D1
    I10["alias: 'parmesan'"] -. aliasOf .-> I11["Ingredient: parmigiano-reggiano"]
```

A forbidden set is the transitive closure over `isA` and `derivedFrom` from every node that `containsAllergen` one of the client's allergens or `violatesDiet` the client's diet, plus the client's exclusions. When the checker rejects a recipe, it returns the path it followed, for example `whey → milk → Allergen: milk`, and the UI displays that path.

## 9. Trust boundaries and security

```mermaid
flowchart LR
    subgraph U["Untrusted"]
        NOTE["Intake note"]
        LLMOUT["LLM output"]
        EXT["External API responses"]
    end
    subgraph G["Validation gates"]
        V1["Size limit 4 KB · UTF-8 normalize"]
        V2["JSON Schema + Pydantic (extra=forbid)"]
        V3["Response schema validation"]
        V4["Citation check · HTML escape"]
    end
    subgraph T["Trusted core"]
        CORE["Service · KG checker · verifier"]
    end
    NOTE --> V1 --> CORE
    LLMOUT --> V2 --> CORE
    EXT --> V3 --> CORE
    CORE --> V4 --> OUT["UI / API response"]
    CORE -. "allowlisted hosts only" .-> NET["Groq · FDC · Kroger"]
```

- **The LLM has no tools and cannot trigger actions.** Its output is data that must pass validation.
- **Secrets** come from the environment as `SecretStr`. A redaction filter covers logs and traces, and a note is logged only as its hash.
- **The API binds to `127.0.0.1` by default.** It also has a CORS allowlist, a per-IP rate limit, security headers, and the stable error envelope.

## 10. Deployment views

```mermaid
flowchart TB
    subgraph LOCAL["A · Native (Linux · macOS · Windows)"]
        L1["uv sync --frozen"] --> L2["nox -s demo<br/>offline, no keys"]
    end
    subgraph DOCKER["B · Docker / Dev Container (amd64 · arm64)"]
        D1["compose: app container<br/>non-root · read-only FS"] --> D2["UI :8501 · API :8000<br/>bound to localhost"]
    end
    subgraph CI["C · GitHub Actions"]
        C1["Matrix: ubuntu · macos · windows"] --> C2["lint · types · tests · security"]
        C2 --> C3["fresh-clone offline demo"]
        C3 --> C4["tag → wheel + image + SBOM → GHCR"]
    end
```

Public hosting is deferred until after grading (see the implementation plan's open items).

## 11. Latency budget (offline mode, laptop CPU)

| Step | Budget |
|---|---|
| Parse (replay / live) | 0.1 s / 2.0 s |
| Constraint compile + KG check | 0.2 s |
| Dense retrieval (all slots) | 0.3 s |
| Rerank (top 20 per slot) | 1.5 s |
| Selection + portions | 0.1 s |
| Linking + verification (cached), including repairs | 1.0 s |
| List + commerce (mock) | 0.2 s |
| Explanation (replay / live) | 0.1 s / 3.0 s |
| **Total** | **≈ 3.5 s replay / ≈ 8.5 s live** (target under 15 s) |

The models load once at startup, outside the per-request budget. CI enforces the budget with the e2e latency test.

## 12. Extension points

| Extension | Port / location | Example |
|---|---|---|
| LLM provider | `ports.LLMProvider` + entry point `nutricart.llm` | OpenAI, vLLM |
| Nutrient source | `ports.NutrientSource` | Open Food Facts |
| Commerce | `ports.CommercePort` + entry point `nutricart.commerce` | Another grocery API |
| Pipeline step | `ports.Step` + `config.pipeline.steps` | Budget filter, cuisine preference |
| Allergen / diet / ingredient | `data/kg/*.yaml` | Mustard, halal |
| Metric | `eval/metrics/` + registry | Cost per compliant plan |
