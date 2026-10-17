# ADR-009: Generate the allergen and diet vocabularies from the KG YAML at build time

- Status: Accepted
- Date: 2026-10-17
- Refines: implementation plan §13.2 ("enums generated at load")

## Context and problem statement

The KG YAML in `data/kg/` is the single source of truth for allergen classes and diets
(ADR-002, plan §13.2). The plan said the `AllergenClass` and `Diet` enums are "generated at
load". The code must also pass `mypy --strict`, and the safety code compares diets and
allergens by value. A typo such as `profile.diet == "vgan"` should fail type checking, not
silently never match.

## Considered options

1. Build `Enum` classes from the YAML when the module is imported.
2. Type the fields as `str` and validate them against the YAML at runtime.
3. Generate a typed module from the YAML with a codegen command, and fail the tests when the
   generated module drifts from the YAML.

## Decision outcome

Chosen option: **3**. `python -m nutricart.codegen` (also run as `uv run nox -s codegen`)
writes `src/nutricart/domain/vocabulary.py`, which contains `Literal` types, ordered tuples
and labels. Three mechanisms keep the YAML authoritative:

- A drift test fails if the committed module differs from what the YAML produces.
- A pre-commit hook regenerates the module when the YAML changes, so "add mustard to the YAML"
  still updates the enum and the schema automatically for anyone with hooks installed.
- The YAML schemas live in `domain/kg_schema.py`, which imports nothing generated. Codegen can
  therefore always run, even when the generated module is stale or missing.

The same codegen also produces `docs/api/openapi.json` and `docs/api/error-codes.md`, each
covered by its own drift test.

### Consequences

- Good: mypy checks every comparison against the vocabulary. The JSON Schema given to the LLM
  and the OpenAPI document enumerate the allowed values.
- Good: importing the package does no file I/O, so it works from any working directory.
- Bad: a contributor without the hooks must run one command after editing the YAML. The
  failing test names that command.
- Rejected option 1: dynamically built enums are opaque to mypy, and import-time file reads
  make imports depend on the working directory.
- Rejected option 2: it gives up static checking of safety-relevant comparisons.

### Revisit when

The vocabulary must change at runtime without a release, for example a per-deployment allergen
list.
