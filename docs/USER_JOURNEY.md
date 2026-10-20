# NutriCart — User Journey Map

Companion to `SYSTEM_DESIGN.md`. This document describes who uses NutriCart, what they go through, and where the system must earn their trust. Journey scores are 1–5, where 5 is a confident, satisfied user.

> **Scope note:** NutriCart is a research prototype that works on synthetic data. It drafts plans **for a professional to review**; it is not a medical device and does not replace the dietitian's judgement.

## 1. Personas

| Persona | Who | Goal | Main worry | Success looks like |
|---|---|---|---|---|
| **Dana, registered dietitian** (primary) | Sees 15–25 clients a week and writes individual plans and lists by hand | Turn an intake note into a safe, on-target plan and shopping list in minutes | An allergen or wrong numbers slipping through | A plan she can check in under 2 minutes and trust |
| **Prof. Reyes, course instructor / grader** | Assesses the project | See that it is more than prompting, that it works end to end, and that the claims hold up | A demo that fails live, or numbers that can't be reproduced | Runs the demo, sees the KG catch a hidden allergen, reproduces the tables |
| **Sam, open-source contributor / researcher** | Finds the repo on GitHub | Reproduce results or extend the system (a new allergen, store, or LLM) | Setup friction, hidden keys, a tangled codebase | Clone → demo in about 5 minutes; an extension added without touching the orchestrator |

## 2. Primary journey: Dana plans a client's week

```mermaid
journey
    title Dana creates a weekly plan
    section Prepare
      Write intake note after session: 3: Dana
      Open NutriCart: 4: Dana
    section Submit
      Paste note and submit: 4: Dana
      Wait for result about 10 s: 3: Dana, NutriCart
    section Clarify (if needed)
      Read clarifying question: 3: Dana, NutriCart
      Answer and resubmit: 4: Dana
    section Review
      Scan plan and profile: 4: Dana, NutriCart
      Check rejected recipes and KG reasons: 5: Dana, NutriCart
      Check nutrition vs targets: 5: Dana, NutriCart
      Read grounded explanation: 4: Dana, NutriCart
    section Revise
      Relay the client's reactions: 4: Dana, Client
      Swap or edit flagged recipes: 4: Dana, NutriCart
      Approve the plan: 5: Dana
    section Deliver
      Review shopping list: 4: Dana, NutriCart
      Share store-matched list with client: 5: Dana, Client
```

### Stage by stage

| Stage | Dana's goal | Actions | Touchpoint (UI) | What NutriCart does | Feelings / pain points | Design response | Metric |
|---|---|---|---|---|---|---|---|
| **1. Prepare** | Capture the client's needs | Writes free text: household size, diet, allergies, calories, dislikes, meals | Her own notes | — | Notes are messy and inconsistent | Accept free text; no form to fill in | — |
| **2. Submit** | Get a draft fast | Pastes the note, clicks **Generate** | Input panel | Validates size; parses into `ClientProfile`; shows a progress state per step | "Is it working?" | Live step indicators; target under 15 s | p50/p95 latency |
| **3. Clarify** *(only if needed)* | Resolve gaps without starting over | Reads the question ("'nuts' — tree nuts, peanuts, or both?"), answers in one line | Clarification card; her original note is kept | Deterministic conflict detection; the LLM only phrases the question | Annoyed by needless questions; relieved by useful ones | Ask only for real ambiguity or infeasibility; keep her input | Clarification precision on adversarial notes |
| **4. Review the plan** | Confirm it matches the client | Scans the profile chips and the meals per day | **Profile** and **Plan** tabs | Shows the parsed profile next to the note, so a misread is easy to spot | Fears the system misread the note | Side-by-side note ↔ parsed fields | Parser F1 |
| **5. Check safety** | Be sure nothing unsafe got in | Opens **Recipes → Rejected** | Rejections with KG path ("whey → milk → milk allergen") | The KG checker fails closed; every rejection carries its reason | **This is the trust moment** | Explainable rejections, never silent | Hidden-allergen recall; violation rate = 0 |
| **6. Check nutrition** | Confirm targets are met | Reads the bars against the targets; notes any repair rounds | **Nutrition** tab | Totals from USDA FDC; ±10% check; repair loop | Distrusts numbers she can't trace | Each ingredient links to its FDC ID; deviations shown | Tolerance rate; linker accuracy |
| **7. Understand** | Explain the plan to the client | Reads the short rationale | **Explanation** tab with citations | RAG over plan facts; citation check drops unsupported claims | Wary of AI "making things up" | Every claim cites a plan item | Groundedness |
| **8. Revise and approve** | Adjust the plan to what the client actually likes | Relays the client's reactions with card buttons (approve, swap, remove ingredient) or a message ("she hates salmon, make Tuesday lighter"), then approves the plan | Recipe cards with flagged recipes first; chat panel; confirmation card | Turns each request into typed actions, re-runs the affected steps, and shows what changed. Learns from rejections. Loosening waits for her click (ADR-024) | Clients only discover dislikes when they see recipes; reviewing 28 cards one by one would feel like a manual | Flag the few recipes worth a look; one approval for the whole plan; every edit re-checked | Actions to approval; final-state success |
| **9. Deliver** | Hand the client something usable | Checks the list, downloads it, shares it | **Shopping list** tab | Units merged and scaled; each item matched to a product at a nearby Kroger; CSV/printable export; optional add-to-cart | Duplicates or odd quantities would embarrass her | Merge by KG ID; round up to purchasable sizes | Item F1; quantity accuracy |

### Moments that matter

1. **First result:** the plan must arrive fast and with visible progress, or Dana stops trusting the tool.
2. **The safety check:** a visible, explained rejection (stage 5) builds more trust than any number of correct plans.
3. **Handoff:** a list with duplicates or strange units undoes the trust built earlier.
4. **The revision:** one sentence from Dana changes the recipes, the list and the numbers, and every change is checked again. Loosening a restriction always asks her first.

## 3. Alternative and failure journeys

| Scenario | Trigger | What Dana sees | Why it's designed this way |
|---|---|---|---|
| **A. Conflicting constraints** | Vegan, 2,800 kcal, no legumes, nuts, or soy | "These constraints leave too few protein sources to reach 2,800 kcal. Relax one of: legumes, soy, nuts, or the calorie target?" | Saying "this can't be done safely" is better than a plan that is wrong |
| **B. Infeasible after repairs** | Targets can't be met with the safe recipes available | `infeasible` + which slot failed and by how much | Fail closed; no near-miss plans marked "ok" |
| **C. LLM slow or erroring** | Groq 429 / timeout | Brief "retrying…" on the parse step, then the result. After retries run out: an error with a request ID, and her note is kept | Bounded retries; never lose her input |
| **D. Grocery API down** | Commerce adapter fails | The full plan and list, with "Store matching unavailable — list ready to download" | Non-safety step degrades gracefully |
| **E. Unknown ingredient** | A recipe has an ingredient that isn't in the KG | That recipe is rejected with reason `unknown_ingredient` | Fail closed; the gap is logged to grow the KG |
| **F. Misparsed note** | Parser drops an exclusion | Dana spots it in the side-by-side view and edits the note | The human-review checkpoint is part of the design |

```mermaid
flowchart LR
    S["Submit note"] --> P{"Parsed and<br/>consistent?"}
    P -- no --> Q["Clarifying question"] --> S
    P -- yes --> PL["Plan"] --> V{"Within ±10%?"}
    V -- "no, repairs left" --> R["Repair"] --> V
    V -- "no, out of repairs" --> I["Infeasible + reason"]
    V -- yes --> L["List"] --> C{"Store API OK?"}
    C -- yes --> OK["Plan + store-matched list"]
    C -- no --> DG["Plan + list, CSV export"]
```

## 4. Instructor / grader journey: the demo and the evaluation

| Step | Action | What they see | What it proves |
|---|---|---|---|
| 1 | `docker compose up` (or `uv sync --frozen && uv run nox -s demo`) | The UI opens; no keys asked for | Reproducible, demoable |
| 2 | **Scenario 1:** typical note | Plan and store-matched list in seconds; the trace panel shows each step | Works end to end; measured per step |
| 3 | **Scenario 2:** hidden allergen, with the *LLM-only baseline* toggle on | The baseline plan contains whey; NutriCart rejects it, citing the KG path | More than prompting (answers the instructor's feedback) |
| 4 | **Scenario 3:** conflicting constraints | A clarifying question, not a bad plan | Neuro-symbolic safety; failure handling |
| 5 | **Scenario 4:** fault toggle (429 / malformed output) | Retries and recovery in the trace | Reliability |
| 6 | **Scenario 5:** revision conversation (suggestion chips offline) | Affected meals re-planned, list and nutrition updated, a confirmation card when a restriction is loosened | An agent acting on tool results, with symbolic safety (ADR-024) |
| 7 | `uv run nox -s eval -- --provider replay` | The report tables reproduced exactly, with a run manifest | Claims can be verified |

## 5. Contributor journey: extend NutriCart

```mermaid
journey
    title Sam adds mustard as an allergen
    section Discover
      Read README and SYSTEM_DESIGN: 4: Sam
    section Setup
      Clone and open Dev Container: 5: Sam
      Run offline demo without keys: 5: Sam
    section Extend
      Add mustard nodes to KG YAML: 5: Sam
      Enum and UI update automatically: 5: Sam
      Add a hidden-allergen test case: 4: Sam
    section Verify
      Run lint types tests: 4: Sam
      Open pull request, CI green on 3 OS: 4: Sam
```

What makes this journey work is the DRY and extendibility design: the KG YAML is the single source for allergens, enums are generated from it, and the orchestrator needs no edits.

## 6. Screen map (demo UI)

```mermaid
flowchart TB
    subgraph Left["Left panel"]
        IN["Intake note box<br/>+ scenario picker"]
        MODE["Mode: offline · cached · live"]
        TOG["Toggles: LLM-only baseline · fault injection"]
        BTN["Generate"]
    end
    subgraph Right["Result tabs"]
        T1["Profile<br/>note ↔ parsed fields"]
        T2["Recipes<br/>kept · rejected + KG path"]
        T3["Nutrition<br/>bars vs targets · repair rounds"]
        T4["Shopping list<br/>store matches · CSV / print"]
        T5["Explanation<br/>cited claims"]
        T6["Trace<br/>step timeline · tokens · cost"]
    end
    subgraph Revise["Revise (M3′)"]
        RC["Recipe cards<br/>approve · swap · remove ingredient<br/>flagged first"]
        CH["Chat<br/>requests · questions · confirmations"]
        AP["Approve plan<br/>gates export and cart"]
    end
    BTN --> T1 & T2 & T3 & T4 & T5 & T6
    T2 --> RC
    RC & CH --> AP
```

**Accessibility (WCAG 2.2 AA targets):**

- every control is labelled
- status is shown as text plus an icon, never color alone
- contrast is checked in both themes
- the full flow works by keyboard
- step progress is announced as text

## 7. Out of scope (possible future work)

- Saving client profiles, or keeping plan versions after the session ends (this would require real PHI handling). Single-slot editing moved into scope with ADR-024.
- Clients using NutriCart directly, with role-based edit rights
- Budget constraints. An estimated weekly cost from one store's prices moved into scope with ADR-036.
- Direct sharing to clients, and multi-store comparison
