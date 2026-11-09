# NutriCart

NutriCart is an AI agent for dietitians. It turns a free-text client intake note into a weekly
meal plan and a shoppable grocery list. Every plan is checked against an allergen and diet
knowledge graph and verified against USDA nutrient data. It is the term project for
CAP 6938: AI Knowledge Systems (UCF).

> **Research prototype, not a medical device.** NutriCart drafts plans for a registered
> dietitian to review. It works on synthetic data only and does not give medical advice.

**Status:** build steps 1 to 9, with parts of steps 10 to 12. From an intake note, NutriCart proposes a checked, reranked
and repaired week, or asks a clarifying question when the constraints conflict. The
dietitian revises the week with recipe buttons or in conversation with the revision agent,
confirms any loosening, and approves it before exporting the shopping list. The benchmark
and its gold annotations are complete ([data card](data/benchmark/DATA_CARD.md)).
See [docs/STATUS.md](docs/STATUS.md) for what is built and [docs/README.md](docs/README.md)
for the documentation map.

## Quick start

You need [uv](https://docs.astral.sh/uv/). NutriCart uses the live services (Groq, USDA
FoodData Central, Kroger) when their keys are set in `.env`, and falls back to the offline demo,
which replays committed responses, when they are not. No GPU is needed, and without keys no
network access is needed after installation.

```bash
uv sync --frozen                    # install the locked environment (Python 3.12)
uv run nox -s demo                  # the demo on http://localhost:8501
uv run nox -s lint types tests      # the quality gate: ruff, mypy --strict, pytest
uv run nox -s api                   # serve the API on http://127.0.0.1:8000
uv run nutricart plan --note-id dev-001   # plan scenario 1 on the command line (--json for all of it)
```

In the demo, pick a scenario or an example note, choose **Review intake**, verify the
structured profile, then choose **Confirm profile and generate plan**:

- **1 · Typical note:** a family week, matched to store products.
- **2 · Hidden allergen:** the safety check rejects whey pancakes for a milk allergy.
- **3 · Conflicting constraints:** a clarifying question instead of a bad plan.
- **4 · Fault toggle:** injected rate limits and malformed replies, retried and recovered,
  shown in Research tools. The **Inject faults** toggle does the same for any note.
- **5 · Revision conversation:** use the suggestion chips in Review week’s conversation panel.

The **Review week** view starts with the week, meal details and every attention flag.
Acknowledge flagged meals, resolve pending restriction decisions, and approve the current
version. Recipe replacements, ingredient edits, undo, restore and unlock are available;
restoring meals always retains the current profile's restrictions.

**Nutrition & profile** shows targets, acceptable ranges, differences and supporting facts.
**Shopping & export** supports owned quantities, product choices, human label review and
session-specific store IDs. After approval, download a versioned CSV or printable HTML
meal plan/checklist. Store descriptions and prices remain inside the app. **Research tools**
is a collapsed sidebar section holding the LLM-only comparison, ingredient details, safety
rejections and traces. **Review flagged meals** shows outstanding findings; **Approve and
continue** opens shopping. Downloads appear above shopping details, with **Back to review**
for further changes. Meal editing controls are grouped under **Change**.

The active plan is preserved if a replacement fails. Editing the intake marks that plan
stale until you generate a replacement or explicitly return to its intake. Sessions are
temporary: download your approved plan and agreed note before leaving. These downloads do
not create a resumable session.

Offline, the chat answers the scenario's suggested requests from recordings. Other free
text needs live mode.

You can also run it with Docker:

```bash
docker compose up --build           # demo on http://localhost:8501, API on http://127.0.0.1:8000
```

Store matching uses the Kroger public API when `KROGER_CLIENT_ID` and `KROGER_CLIENT_SECRET`
are set. NutriCart is not affiliated with or endorsed by Kroger. Offline, it matches against
invented "Demo Market" products instead, because Kroger's terms forbid keeping its responses.
Check each product's label for allergens: a store product's recipe can differ from the
ingredient NutriCart checked.

The API answers `GET /v1/health`, `GET /v1/ready` and `POST /v1/plans` (body
`{"note": "...", "answers": []}`). A plan or a clarifying question comes back in the success
envelope with `data.status`; an infeasible week is a 422 `INFEASIBLE_PLAN` naming each
deviation. The OpenAPI document is at `/v1/openapi.json`, and interactive docs are at `/docs`.

## Development

| Command | What it does |
|---|---|
| `uv run nox -s lint types tests` | Formatting, lint, strict types, tests. Run before every change is declared done. |
| `uv run nox -s security` | gitleaks, pip-audit, the runtime license allowlist, REUSE. Needs `gitleaks` on `PATH`. |
| `uv run nox -s codegen` | Regenerates every derived artifact (vocabulary, API contract docs, KG export, recipes, nutrient table, offline store products) from its source. |
| `uv run nox -s demo` | Serves the Streamlit demo. Streamlit's usage statistics and public-address lookup are off. |
| `uv run nox -s record -- --split dev` | Records live LLM replies for the benchmark notes into `data/fixtures/`, for offline replay. Needs the keys. |
| `uv run nox -s eval -- run --config config/ablations/A1.yaml --split dev` | Runs an ablation over a split (A0 is the single-prompt baseline, A1 full NutriCart) and writes its results, metrics and manifest to `eval/runs/`. Set `NUTRICART_MODE=offline` to replay fixtures. |
| `uv run nox -s eval -- report` | Gathers the newest run of each configuration into `eval/reports/summary.md`, with their manifests. |
| `uv run nox -s eval -- links --split dev` | Scores the naive, hybrid and cascade linkers on the gold FoodData Central links, offline. |
| `uv run nox -s eval -- ranking --split dev` | Scores nDCG@10 and Recall@20 on both recipe libraries, in dense order and reranked, offline. |
| `uv run nox -s eval -- groundedness --split dev` | Writes the sheet for labelling the plan explanations' claims. |
| `uv run nox -s eval -- components --split dev` | Scores hidden-allergen precision and recall for the graph and keyword checkers, and shopping-list item F1 and quantity accuracy, offline. |
| `uv run nox -s eval -- relevance-review-score` | Scores the author's review of the drafted relevance grades (`data/benchmark/relevance_review.csv`; see `data/benchmark/ANNOTATION_GUIDE.md`). |
| `uv run nox -s eval -- groundedness-score` | Scores each judge's labels of the sheet (`data/benchmark/groundedness_<judge>.csv`), their agreement and the author's check. |
| `uv run nox -s eval -- run --config config/ablations/A1.yaml --split dev --k 5` | Runs each note five times for pass^k. Attempts after the first need their own recorded replies (`record -- --attempts 5`). |
| `uv run nox -s eval -- run --config config/ablations/A1.yaml --faults config/faults/eval.yaml` | A fault run: seeded timeouts, 429s, 5xx and malformed replies, with the recovery rate. |
| `uv run nox -s eval -- taxonomy --split dev` | Samples 30 failures from the newest A1 runs into a sheet, labelling those the record settles by rule (ADR-053). |
| `uv run nox -s eval -- taxonomy-score --split dev` | Scores the judges' labels of the newest sheet (`taxonomy_<judge>.csv` beside it, prompt in `eval/prompts/taxonomy_judge.md`): categories per judge and their agreement. |
| `uv run nox -s record -- explanations` | Records the explanations of the demo scenarios' first plans, so the Explanation tab works offline. Needs the keys. |
| `uv run pre-commit install` | Installs the hooks: ruff, mypy, gitleaks, REUSE and codegen. |

Configuration lives in [`config/base.yaml`](config/base.yaml). Every value can be overridden
with an environment variable, and each one is documented in [`.env.example`](.env.example).
Secrets come only from the environment. Put only the keys, and the values you mean to change,
in `.env`: a value set there overrides the mode profiles too.

## Architecture

The project uses ports and adapters. The LLM parses notes and writes explanations but never
selects recipes or decides safety (ADR-001). Retrieval, the KG checker and the nutrition
verifier do that work. See [docs/SYSTEM_DESIGN.md](docs/SYSTEM_DESIGN.md).

## License

Code is licensed under [MIT](LICENSE). Documentation and project data are licensed under
CC BY 4.0. Per-file licensing follows [REUSE](https://reuse.software/) (see `REUSE.toml` and
`LICENSES/`), and third-party attributions are in [NOTICE](NOTICE).
