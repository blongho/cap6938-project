<!--
SPDX-FileCopyrightText: 2026 Longho Bernard
SPDX-License-Identifier: CC-BY-4.0
-->

# ADR-044: Vegetable oil is soybean oil

- Status: Accepted
- Date: 2026-10-20
- Refines: ADR-040 (knowledge graph v2), which left this open

## Context and problem statement

The graph's modelling rules say a highly refined oil keeps its source allergen, because a
recipe line cannot say how refined its oil is. Yet "vegetable oil" was related to nothing,
although in the United States it is usually soybean oil. Its aliases also mixed oils from
different sources: canola, rapeseed and sunflower.

## Decision outcome

- `vegetable_oil` is derived from `soybean_oil`, so it carries the soy allergen.
- Canola (rapeseed) oil and sunflower oil become their own ingredients, with no allergen.
  A recipe that names them is not affected.
- The relevance judgments define grade 0 as "unsafe for the note". Twenty grades on three
  notes became unsafe and were set to 0: dev-024, test-006 and test-016. This follows from the
  definition, is not a judgement, and touches the test split. No note lost its grade-3 recipe.

### Consequences

- Good: a soy-allergic client is no longer planned a recipe with soybean oil under another
  name.
- Bad: soy-free plans have fewer recipes. Every recipe with vegetable oil is now unsafe for
  them.

### Revisit when

The library's recipes name their oil more precisely, or the project targets a market where
vegetable oil usually comes from another source.
