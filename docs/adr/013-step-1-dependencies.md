# ADR-013: Dependency set for the repository skeleton

- Status: Accepted
- Date: 2026-10-17

## Context and problem statement

CLAUDE.md requires every dependency to be added with `uv add` and justified. Runtime
dependencies must not be copyleft or of unknown license. Build step 1 needs settings, schemas,
an HTTP API and tracing, and nothing more. Later steps add their own dependencies with their
own justification.

## Decision outcome

**Runtime dependencies.** `nox -s security` enforces a permissive-only allowlist on these.

| Package | Why | License |
|---|---|---|
| pydantic | Validated, schema-generating data shapes (plan §2) | MIT |
| pydantic-settings | Environment parsing for nested settings and `.env` files | MIT |
| pyyaml | Reads the layered YAML config and KG files with `safe_load` | MIT |
| fastapi | HTTP interface with OpenAPI 3.1 generated from the models | MIT |
| uvicorn | ASGI server for the API (plain, without the `standard` extras) | BSD-3-Clause |
| opentelemetry-api, opentelemetry-sdk | Spans with GenAI semantic conventions (plan §6) | Apache-2.0 |

**Development dependencies.** These are never shipped.

| Package | Why |
|---|---|
| ruff, mypy, types-pyyaml | Formatting, linting and strict typing (plan §13.5) |
| pytest, hypothesis | Tests and the fail-closed property test |
| httpx | Client for FastAPI's `TestClient` |
| nox | Cross-platform task runner (ADR-008) |
| pre-commit | Local hooks: ruff, mypy, gitleaks, REUSE, codegen |
| pip-audit, pip-licenses | Vulnerability and license gates |
| reuse | REUSE 3.x compliance (GPL-3.0, so allowed only as a development tool) |

### Consequences

- Starlette 1.8 deprecates `httpx` in its test client in favour of `httpx2`, published by the
  Pydantic organization. Adding `httpx2` was held back for the author's review. Until then,
  pytest ignores that one deprecation warning, and every other warning is an error.
- When `httpx` becomes a runtime dependency in build step 4, its transitive dependency
  `certifi` (MPL-2.0, weak copyleft) will fail the license allowlist. That needs a recorded
  exception or a different CA bundle, decided in that step.
