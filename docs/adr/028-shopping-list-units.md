# ADR-028: Shopping-list units from a small project table, rounded up by how people buy

- Status: Accepted
- Date: 2026-10-19
- Refines: implementation plan §5.6, which named `pint` plus a custom table

## Context and problem statement

The list builder must merge the week's lines, scale them to the household and express each
item in a buyable amount. The plan named `pint` for unit handling. The library uses ten
units: `g`, `ml`, `tsp`, `tbsp`, `cup`, `pinch`, `piece`, `clove`, `can` and `slice`. The
committed nutrient table already holds a gram weight for every non-gram unit each ingredient
is used with (ADR-025).

## Decision outcome

- **No new dependency.**
  - Conversions use exact definitions: an ounce is 28.349523125 g, and a fluid ounce is
    29.5735 ml.
  - The spoon volumes are the ones the nutrient linker already uses (`MILLILITRES`).
  - Cross-unit conversions go through the nutrient table's gram weights, so the list and the
    nutrition check agree on every quantity.
- **The units an ingredient is used with decide how it is bought:**
  - spoon measures only: by the spoon, switching to fluid ounces above 8 tbsp;
  - `ml`, possibly with spoon measures: by the fluid ounce;
  - one count unit, possibly with weighed lines: by that count;
  - anything else: by weight, in ounces under a pound and quarter pounds from there.
- **Rounding.** Totals always round up. Sums are settled to 0.001 first, so 2.0000000001
  cans stays 2. The rounding steps are settings.
- **What a line carries.** Each item carries its unrounded weight in grams (for matching
  package sizes) and the planned recipes that use it.
- **Left off the list.** `shopping.not_bought` (default `[water]`) lists ingredients that are
  never bought.
- **The CSV export.**
  - Columns: item, quantity, unit, recipes, store product id and packages.
  - Product descriptions stay in the app, as ADR-022 requires.
  - A cell a spreadsheet would read as a formula gets a leading apostrophe.

### Considered options

1. **A project table plus the nutrient table's gram weights.** Chosen.
2. **`pint` plus a custom table.** Rejected for now: it adds a dependency for ten units, and
   it cannot convert volume to weight without the nutrient table anyway.

### Consequences

- Good: the list is deterministic and exact, and it agrees with the nutrition check.
- Bad: a new unit in a recipe needs a line in `shopping/units.py` as well as a gram weight.
  The library's codegen already fails on a unit the nutrient table cannot weigh.

### Standards followed

- U.S. customary units as defined by NIST Handbook 44, Appendix C.
- OWASP's guidance on CSV injection.

### Revisit when

Revisit this decision when the evaluation library (ADR-023) brings units this table lacks,
or when item F1 and quantity accuracy on `gold_lists.jsonl` (step 8) show rounding errors.
