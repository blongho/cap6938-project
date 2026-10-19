# NutriCart

NutriCart is an AI agent for dietitians. It turns a free-text client intake note into a weekly
meal plan and a shoppable grocery list. Every plan is checked against an allergen and diet
knowledge graph and verified against USDA nutrient data. It is the term project for
CAP 6938: AI Knowledge Systems (UCF).

> **Research prototype, not a medical device.** NutriCart drafts plans for a registered
> dietitian to review. It works on synthetic data only and does not give medical advice.

**Status:** build steps 1 to 8. The thin end-to-end demo works: from an intake note to a
checked week, a shopping list matched to store products and a CSV export, offline or live.
The benchmark and its gold annotations are complete ([data card](data/benchmark/DATA_CARD.md)).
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
uv run python -m nutricart.planner --note-id dev-001   # print a proposed week for scenario 1
```

In the demo, pick an example note (dev-001 is scenario 1) and choose **Generate plan**. The
tabs show the parsed profile, the week and the recipes the safety check rejected, the
nutrition against its targets, the shopping list with its store matches and CSV download, and
the trace of every step.

You can also run it with Docker:

```bash
docker compose up --build           # demo on http://localhost:8501, API on http://127.0.0.1:8000
```

Store matching uses the Kroger public API when `KROGER_CLIENT_ID` and `KROGER_CLIENT_SECRET`
are set. NutriCart is not affiliated with or endorsed by Kroger. Offline, it matches against
invented "Demo Market" products instead, because Kroger's terms forbid keeping its responses.
Check each product's label for allergens: a store product's recipe can differ from the
ingredient NutriCart checked.

The API answers `GET /v1/health` and `GET /v1/ready`. The OpenAPI document is at
`/v1/openapi.json`, and interactive docs are at `/docs`.

## Development

| Command | What it does |
|---|---|
| `uv run nox -s lint types tests` | Formatting, lint, strict types, tests. Run before every change is declared done. |
| `uv run nox -s security` | gitleaks, pip-audit, the runtime license allowlist, REUSE. Needs `gitleaks` on `PATH`. |
| `uv run nox -s codegen` | Regenerates every derived artifact (vocabulary, API contract docs, KG export, recipes, nutrient table, offline store products) from its source. |
| `uv run nox -s demo` | Serves the Streamlit demo. Streamlit's usage statistics and public-address lookup are off. |
| `uv run nox -s record -- --split dev` | Records live LLM replies for the benchmark notes into `data/fixtures/`, for offline replay. Needs the keys. |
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
