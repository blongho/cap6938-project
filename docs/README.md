# Documentation map

> **Index.** It lists every document, who it is for, and which document is authoritative
> for what. Add a row in the same change that adds a document.

## Start here

| If you are… | Read |
|---|---|
| New to the project | [`../README.md`](../README.md), then [`SYSTEM_DESIGN.md`](SYSTEM_DESIGN.md) |
| Checking what is built | [`STATUS.md`](STATUS.md) |
| Planning or grading scope | [`PROJECT_PLAN.md`](PROJECT_PLAN.md) |
| Implementing a build step | [`IMPLEMENTATION_PLAN.md`](IMPLEMENTATION_PLAN.md) and [`adr/`](adr/README.md) |
| Designing the UI or a failure path | [`USER_JOURNEY.md`](USER_JOURNEY.md) |
| Calling the API | [`api/openapi.json`](api/openapi.json) and [`api/error-codes.md`](api/error-codes.md) |
| Configuring a deployment | [`../.env.example`](../.env.example) |
| Writing the final report | [`REPORT_NOTES.md`](REPORT_NOTES.md) |
| Using or extending the benchmark | [`../data/benchmark/DATA_CARD.md`](../data/benchmark/DATA_CARD.md) |

## Authority rules

- **What is built:** only [`STATUS.md`](STATUS.md). Other documents describe intent.
- **Why something was decided:** the [ADR log](adr/README.md). Entries are immutable. A
  reversal is a new ADR.
- **The runtime contract:** [`api/`](api/). These files are generated from the code by
  `uv run nox -s codegen` and checked by tests. Never edit them by hand.
- **Configuration:** `config/base.yaml` holds the defaults. `.env.example` documents them and
  is checked by tests.
- **Plans** (`PROJECT_PLAN.md`, `IMPLEMENTATION_PLAN.md`, `SYSTEM_DESIGN.md`,
  `USER_JOURNEY.md`) state intent and may describe things not built yet.

## Documents

| Document | Kind | Audience |
|---|---|---|
| [PROJECT_PLAN.md](PROJECT_PLAN.md) | Plan | Instructor, author |
| [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md) | Plan | Contributors |
| [SYSTEM_DESIGN.md](SYSTEM_DESIGN.md) | Plan (architecture) | Contributors, graders |
| [USER_JOURNEY.md](USER_JOURNEY.md) | Plan (UX) | Contributors, graders |
| [STATUS.md](STATUS.md) | Status | Everyone |
| [REPORT_NOTES.md](REPORT_NOTES.md) | Notes (dated findings with evidence) | Author |
| [../data/benchmark/DATA_CARD.md](../data/benchmark/DATA_CARD.md) | Reference (benchmark files, how they were made, limits) | Author, evaluators, graders |
| [adr/](adr/README.md) | Decision records | Contributors |
| [api/openapi.json](api/openapi.json) | Contract (generated) | API clients |
| [api/error-codes.md](api/error-codes.md) | Contract (generated) | API clients |
