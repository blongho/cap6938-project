# NutriCart

NutriCart is an AI agent for dietitians. It turns a free-text client intake note into a weekly
meal plan and a shoppable grocery list. Every plan is checked against an allergen and diet
knowledge graph and verified against USDA nutrient data. It is the term project for
CAP 6938: AI Knowledge Systems (UCF).

> **Research prototype, not a medical device.** NutriCart drafts plans for a registered
> dietitian to review. It works on synthetic data only and does not give medical advice.

**Status:** build step 1, the repository skeleton. See [docs/STATUS.md](docs/STATUS.md) for
what is built and [docs/README.md](docs/README.md) for the documentation map.

## Quick start

You need [uv](https://docs.astral.sh/uv/). No API keys, GPU or network access are needed after
installation.

```bash
uv sync --frozen                    # install the locked environment (Python 3.12)
uv run nox -s lint types tests      # the quality gate: ruff, mypy --strict, pytest
uv run nox -s api                   # serve the API on http://127.0.0.1:8000
```

You can also run it with Docker:

```bash
docker compose up --build           # API on http://127.0.0.1:8000 (localhost only)
```

The API answers `GET /v1/health` and `GET /v1/ready`. The OpenAPI document is at
`/v1/openapi.json`, and interactive docs are at `/docs`.

## Development

| Command | What it does |
|---|---|
| `uv run nox -s lint types tests` | Formatting, lint, strict types, tests. Run before every change is declared done. |
| `uv run nox -s security` | gitleaks, pip-audit, the runtime license allowlist, REUSE. Needs `gitleaks` on `PATH`. |
| `uv run nox -s codegen` | Regenerates the vocabulary module and API contract docs from their sources. |
| `uv run pre-commit install` | Installs the hooks: ruff, mypy, gitleaks, REUSE and codegen. |

Configuration lives in [`config/base.yaml`](config/base.yaml). Every value can be overridden
with an environment variable, and each one is documented in [`.env.example`](.env.example).
Secrets come only from the environment.

## Architecture

The project uses ports and adapters. The LLM parses notes and writes explanations but never
selects recipes or decides safety (ADR-001). Retrieval, the KG checker and the nutrition
verifier do that work. See [docs/SYSTEM_DESIGN.md](docs/SYSTEM_DESIGN.md).

## License

Code is licensed under [MIT](LICENSE). Documentation and project data are licensed under
CC BY 4.0. Per-file licensing follows [REUSE](https://reuse.software/) (see `REUSE.toml` and
`LICENSES/`), and third-party attributions are in [NOTICE](NOTICE).
