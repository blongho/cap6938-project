# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog 1.1](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- Repository skeleton (build step 1): the uv project and lockfile, nox sessions, layered
  configuration with environment overrides, domain models, typed errors and ports.
- Middleware for tracing, caching, rate limiting, retry and fault injection.
- JSON logging and JSONL tracing with redaction.
- A FastAPI interface with liveness and readiness probes.
- Codegen for the KG vocabularies and API contract documents.
- Docker, Compose, a Dev Container and the CI workflow.
- REUSE licensing.

### Changed

- The commerce step now targets Kroger instead of Instacart, which closed new developer
  applications (ADR-014). `CommercePort` is store-neutral (`match_products`, `checkout`),
  `PlanResult.instacart_url` is replaced by `PlanResult.commerce`, and the
  `INSTACART_API_KEY` variable is replaced by `KROGER_CLIENT_ID` and `KROGER_CLIENT_SECRET`.
