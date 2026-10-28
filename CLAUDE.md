# CLAUDE.md — NutriCart

NutriCart is an AI agent for dietitians. It takes a free-text client intake note and returns a weekly meal plan that has been checked for safety and verified for nutrition, plus a shopping list matched to grocery products through the Kroger API. It is the individual term project for **CAP 6938: AI Knowledge Systems (UCF)**, it will be released as **open source**, and it **must be demoable**.

## Read first

- `docs/PROJECT_PLAN.md` covers scope, the course mapping, evaluation, the demo, milestones, and licensing.
- `docs/IMPLEMENTATION_PLAN.md` covers architecture, interfaces, the build order (§10), ADRs (§11), and engineering standards (§13).
- `docs/SYSTEM_DESIGN.md` has the C4 views, pipeline, sequence, states, data model, KG schema, trust boundaries, and latency budget.
- `docs/USER_JOURNEY.md` has personas, the journey stages, failure journeys, and the UI screen map.

These documents are the source of truth. If a request conflicts with them, say so before writing code. When a decision changes, update the plan or add an ADR under `docs/adr/` (MADR format).

## Non-negotiable rules

1. **The LLM never selects recipes and never makes safety decisions.** It parses notes, phrases clarifying questions, and writes grounded explanations. Recipe selection is retrieval → KG filter → rerank → portions. Safety is decided by the KG checker and the nutrition verifier. (ADR-001)
2. **Fail closed.** An unknown ingredient, a failed validation, or an exhausted repair loop must never produce `status="ok"`.
3. **Runs without keys.** `offline` mode (replay of hand-written LLM, FDC, and Kroger-shaped fixtures) must work from a fresh clone with no API keys, no network, and no GPU, on Linux, macOS, and Windows.
4. **DRY.** Keep one source of truth per fact (implementation plan §13.2):
   - Data shapes live in `domain/models.py`.
   - Allergens and diets live in `data/kg/*.yaml`.
   - Defaults live in `config/base.yaml`; ablation configs hold overrides only.
   - Retry, cache, faults, tracing, and rate limiting live in `middleware/` and are never re-implemented inside adapters.
5. **Ports and adapters.** External services are reached only through Protocols in `ports/`. The interfaces (`cli`, `api`, `ui`) call `service.py` and contain no business logic.
6. **Never commit or push.** Write changes to disk only. The author stages and commits everything.
7. **Licensing.** Never add data to the repo unless its license allows redistribution. Never commit Kroger keys, OAuth tokens, real API responses, or logos. Commerce fixtures are hand-written. Every recipe row carries `source` and `license` fields. Every new file needs SPDX/REUSE information.

## Commands

The skeleton may not exist yet. Build-order step 1 creates it.

```bash
uv sync --frozen                     # install from lockfile
uv run nox -s lint types tests       # ruff, mypy --strict, pytest
uv run nox -s security               # gitleaks, pip-audit, pip-licenses
uv run nox -s index                  # build recipe embeddings
uv run nox -s demo                   # Streamlit demo, offline mode
uv run nox -s eval -- --config config/ablations/A1.yaml --split dev
docker compose up                    # UI :8501, API :8000 (bound to 127.0.0.1)
```

Run `lint types tests` before declaring any task done. Never claim that tests, builds, or evaluations passed unless you ran them in this session and saw them pass.

## Code conventions

- **Python and tooling:**
  - Python 3.12, with full type hints; `mypy --strict` must pass.
  - Use `ruff` for formatting and linting.
  - Write Google-style docstrings explaining *why*, not *what*.
- **Data models:**
  - Use Pydantic v2 with `extra="forbid"` on every external-facing model.
  - Use `Decimal` for quantities and nutrients; never `float` for nutrient arithmetic.
- **Time and text:**
  - Store timestamps as UTC and format them as ISO 8601.
  - Use UTF-8 everywhere.
- **Errors:**
  - Raise typed errors from `domain/errors.py`, each with a stable `code`.
  - API errors use this envelope:
    `{"success": false, "message", "code", "errors", "request_id"}`
  - Never expose stack traces or secrets.
- **Prompts:** keep them in `prompts/*.j2`, never inline. A prompt's hash is recorded in traces.
- **Config:** add settings to `config/base.yaml` and `config.py`. Never hardcode keys, URLs, model IDs, thresholds, or paths.
- **Determinism:**
  - Set seeds in one place.
  - Use LLM temperature 0.
  - Pin Hugging Face model revisions by commit hash.
- **Dependencies:** add them with `uv add` only, and justify each new one. Copyleft or unknown licenses are not allowed in runtime dependencies.
- **Commit messages:** suggest them, but don't run them. Use this shape:

  ```
  feat(eval): ranking evaluation on both libraries

  - Add nDCG@10 and Recall@20 per library, dense and reranked
  - Add eval ranking subcommand writing ranking.json
  ```

  - The topic line is at most 50 characters, in Conventional Commits form
    (`type(scope): summary`), with no trailing period.
  - A blank line follows the topic.
  - The body is a list of `- ` bullets, one per change. Every line is at most 72
    characters, counting the `- `. Split a long item into two bullets rather than
    wrapping it.
  - No `Co-Authored-By` or other trailer.
  - When showing the command, use single quotes: `git commit -m '...'`.

## Security

- The intake note and all LLM output are untrusted. Pass the note to the LLM as delimited data. Validate LLM output with JSON Schema and Pydantic before using it. Escape LLM text in the UI. Never execute LLM output or fetch URLs taken from it.
- Read secrets only through `SecretStr` from the environment. Never log them; logs record the note's hash, not its text.
- Outbound HTTP goes only to the host allowlist in config. Every call has a timeout. Only idempotent calls are retried, with bounded exponential backoff plus jitter.
- The data is synthetic only. Never add real client data.

## Testing

- Every feature and every bug fix comes with tests.
  - Unit tests cover logic.
  - Integration tests run adapters against fixtures.
  - E2E tests run the four demo scenarios in `offline` mode.
- Keep the Hypothesis property test green: no plan containing a forbidden ingredient can reach `status="ok"`.
- Turn every failure in the failure taxonomy into a regression test.
- Never delete, skip, or weaken tests just to make the build pass.

## Evaluation integrity

- Tune only on the `dev` split, and report `test` results once per configuration.
- Every reported number needs a `run_manifest.json`.
- Report results separately for each LLM provider; never mix them.

## Definition of done

The task meets its acceptance criterion in §10. The `lint`, `types`, and `tests` sessions pass. The offline demo still runs. Docs and ADRs are updated if behavior changed. No secrets, debug code, or dead code remain. Stop and summarize what changed and what was verified, and leave the committing to the author.
