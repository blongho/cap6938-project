<!--
SPDX-FileCopyrightText: 2026 Longho Bernard
SPDX-License-Identifier: CC-BY-4.0
-->

# ADR-036: Store prices and an estimated weekly cost, at one configured store

- Status: Accepted
- Date: 2026-10-19
- Refines: ADR-022 (Kroger's terms) and ADR-027 (the store search port); moves "pricing" out
  of the user journey's out-of-scope list

## Context and problem statement

The author asked for the week's cost on the shopping list and for the store's name on the
page. Kroger returns prices only for a search at one store location, and the configured
location was empty. Kroger has no grocery store within 100 miles of the author's Orlando
ZIP code (32839): the Locations API returns only a delivery spoke, whose search returns no
products.

## Decision outcome

- **One configured store.** `commerce.location_id` defaults to Kroger Northland Village,
  Columbus OH 43229 (`01600593`), and `commerce.location_name` holds the name the page
  shows. The name is the operator's text, so showing it needs no call to Kroger.
- **Prices in the store-neutral shape.** `StoreProduct.price` is one package's price today:
  Kroger's promotional price when it is above 0 and below the regular one, else the regular
  price, in cents, as `Decimal`. A match carries it as `ProductMatch.price`.
- **The estimate is the matcher's.** `CommerceResult` holds `estimated_cost` (packages times
  price over the items to buy), `pantry_cost` (the same over pantry staples, as an upper
  bound) and `unpriced` (items to buy without a price), in `currency` (USD). The page only
  shows these numbers, labelled as an estimate that counts whole packages.
- **Prices are never kept.** Like product descriptions, they stay in the session's result:
  never committed, cached or written to the CSV (ADR-022).
- **Offline prices are invented,** like the offline products, in `data/commerce/products.yaml`.
- **Budget constraints stay out of scope.** The cost is shown, not planned against.

### Considered options

1. **Configured store, prices on matches, totals from the matcher.** Chosen.
2. **Look the store's name up through the Locations API.** Rejected for now: one more live
   call and a new port operation for a label the operator already knows.
3. **Totals computed by the page.** Rejected: the page only presents the service's numbers.

### Consequences

- Good: the dietitian sees what the week costs at the client's store.
- Bad: the estimate overstates a week's spend, because a jar or a bag lasts longer than a
  week; the page says so and keeps pantry staples apart.
- Bad: the default store suits the demo, not every client; an operator sets another with
  `NUTRICART_COMMERCE__LOCATION_ID` and `NUTRICART_COMMERCE__LOCATION_NAME` together.
- Measured once, live, on dev-001: 74 of 81 items priced; the run took 79 s, almost all of
  it store searches at one per second.

### Revisit when

The product-match audit (step 13) checks package counts and prices, or a client's store is
outside Kroger's area.
