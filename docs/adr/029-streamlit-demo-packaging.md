# ADR-029: The Streamlit demo in its own dependency group and image, with nothing phoning home

- Status: Accepted
- Date: 2026-10-19

## Context and problem statement

The implementation plan names Streamlit for the demo (§7). Streamlit 1.66 brings about
200 MB of dependencies (pandas, pyarrow, altair and others). By default it reports anonymous
usage statistics, and on startup it asks `checkip.amazonaws.com` for the machine's public
address. The API image should not carry any of this, and the demo must make no network call
beyond NutriCart's own, especially offline.

## Decision outcome

- **A separate dependency group.**
  - Streamlit is in a `ui` dependency group. It installs by default for development and CI,
    so the end-to-end test runs everywhere, and never into the API's runtime.
  - The security session checks the licenses of the runtime and of the demo's environment.
    All of Streamlit's tree passes the allowlist.
- **A separate image target.**
  - The Dockerfile has an `api` target, the default (371 MB), and a `demo` target (871 MB).
  - `docker compose up` serves the demo on 127.0.0.1:8501 and the API on 127.0.0.1:8000.
  - Both containers run read-only, without capabilities and as a non-root user.
- **The launcher fixes the privacy flags.** `nutricart-demo` (`nox -s demo`) starts
  Streamlit with:
  - headless mode;
  - usage statistics off;
  - the file watcher off;
  - developer mode off;
  - a set public address (`ui.public_address`, default `localhost`), which stops the
    public-address lookup.
- **The page holds no logic.** It calls `NutriCartService` only, and it shows text from a
  note or a model with every markdown character escaped.
- **The demo is tested end to end.** Streamlit's `AppTest` runs the page headlessly:
  scenario 1 must plan, list and match offline within the plan's 15-second budget, and an
  ambiguous note must ask instead of planning.

### Considered options

1. **A `ui` group and a separate image target.** Chosen.
2. **Streamlit as a runtime dependency.** Rejected: it would add about 500 MB to the API
   image.
3. **The demo calling the HTTP API.** Rejected for now: it doubles the moving parts of the
   demo, and the API has no planning endpoint yet.

### Consequences

- Good: the API image is unchanged, and the demo runs from a fresh clone with
  `uv run nox -s demo` or `docker compose up`.
- Bad: two images to build, and the demo image is large.

### Revisit when

Revisit this decision when the API gains a planning endpoint the demo could call, or when
Streamlit changes its telemetry or startup network behaviour.
