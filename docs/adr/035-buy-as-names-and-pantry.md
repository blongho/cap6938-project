<!--
SPDX-FileCopyrightText: 2026 Longho Bernard
SPDX-License-Identifier: CC-BY-4.0
-->

# ADR-035: Buy-as names for foods sold in several forms, and a pantry section

- Status: Accepted
- Date: 2026-10-19
- Refines: ADR-027 (the shared matcher) and ADR-028 (shopping-list units)

## Context and problem statement

A live run matched the week's "1 tsp cinnamon" to cinnamon sticks. Two causes:

- **The item named no form.** The list used the graph's label, "Cinnamon". Ground cinnamon
  and cinnamon sticks scored the same on the name (0.686 each), and the sticks won on size
  fit: a teaspoon is a larger share of a 0.75 oz pack than of a 2.37 oz jar (0.517 against
  0.492). The recipes measure ground cinnamon, and the nutrient table links
  "Spices, cinnamon, ground".
- **The row read as "buy 1 tsp".** The list's quantity is what the recipes need; what to buy
  is the match's packages. The demo showed them in separate columns, so the row read as a
  purchase of one teaspoon. And a kitchen usually already holds the jar.

## Decision outcome

- **`buy_as` in `data/kg/ingredients.yaml`.** An ingredient sold in several forms, of which
  the recipes use one, names that form: `Ground cinnamon`, `Ground nutmeg`, `Ground
  turmeric`, `Ground cumin`, `Ground coriander`, `Ground cardamom`, `Ground black pepper`
  and `Ginger root`. The list item and the store search use it in place of the label. The
  matcher already refuses a product that lacks a word of the item's name, so cinnamon sticks
  are no longer candidates. A buy-as name also resolves to its ingredient when a note uses
  it. A `buy_as` equal to the label is rejected.
- **Labels stay as they are.** The label feeds the FoodData Central search that built the
  nutrient table; changing it would change those queries and their recorded responses.
- **Needed and Buy.** The demo shows "Needed" (the recipes' amount, e.g. 1 tsp) and "Buy"
  (whole packages of the matched product, e.g. 1 x 2.37 oz).
- **A pantry section.** `shopping.pantry` lists the graph ids of seasonings, cooking oils,
  vinegars and baking staples. These items stay on the list and are matched like any other,
  but come last under "Check the pantry", marked `pantry` in the CSV's new `section` column.
  It sits next to `shopping.not_bought` because it is the same kind of shopping policy.

### Considered options

1. **Buy-as names in the graph, plus a configured pantry.** Chosen.
2. **Change the labels.** Rejected: it changes the nutrient linker's queries.
3. **Penalize whole-form words in the matcher** ("stick", "whole", "seed"). Rejected: "whole"
   is also whole milk and whole wheat, and it cannot ask for a form the matcher penalizes.
4. **Derive the form from the nutrient table's FoodData Central description.** Rejected:
   "dried" there would demand dried pumpkin seeds, and "cumin seed" is FDC's entry for cumin
   in general.
5. **Drop pantry items from the list.** Rejected: the dietitian must still see every item, and
   a household may lack one.

### Consequences

- Good: the list names what to put in the basket, and the form the nutrition check counted.
- Good: offline mode shows the matcher passing over cinnamon sticks, whole coriander seed and
  ground ginger.
- Bad: a buy-as word a store leaves out of its description leaves the item unmatched. It stays
  on the list, so this costs match rate, not completeness.
- Bad: pantry items still cost one store search each in live mode.

### Revisit when

- The product-match audit (step 13) shows buy-as items unmatched, or other foods matched in
  the wrong form. Herbs are the likely next case: dried jars rarely say "dried", so oregano
  has no buy-as name, and fresh herbs were left as they are.
- Gold-list evaluation (step 11) needs pantry items scored apart.
