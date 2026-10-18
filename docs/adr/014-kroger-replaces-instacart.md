# ADR-014: Kroger replaces Instacart behind a store-neutral commerce port

- Status: Accepted
- Date: 2026-10-18
- Supersedes: ADR-004 (implementation plan §11)
- Amends: the secret names listed in ADR-011

## Context and problem statement

The proposal ended the pipeline with an Instacart shopping-list link, and ADR-004 made a mock
Instacart adapter the offline default until an API key was approved. On 2026-10-18 the
Instacart Developer Platform page stated that it is not accepting new applications and has no
waitlist. The live integration cannot be built, and a mock of a service the project will
never call is dead code.

The step still has to show the agent acting on the real world, have its own metric, and run
offline without keys (CLAUDE.md rule 3).

## Considered options

1. Kroger: product matching through the public Products API, plus an optional add-to-cart via
   OAuth, behind a store-neutral port.
2. No live store: an Instacart-shaped mock plus a CSV export.
3. Open Food Facts for product matching, with no store or cart.

## Decision outcome

Option 1.

- The `CommercePort` is store-neutral: `match_products(items, location_id)` returns one
  `ProductMatch` per shopping-list item, and `checkout(matches, idempotency_key)` returns a
  `CommerceResult`. An item without a product stays on the list as unmatched.
- Kroger is the only adapter. It searches products with a client-credentials token and can
  optionally add matched items to the user's own cart through an OAuth login. No order is
  ever placed.
- Offline runs replay hand-written fixtures in Kroger's response shape through the existing
  cache middleware (ADR-010), so there is no separate mock adapter.
- The CSV/printable export is part of the shopping-list step, not a store adapter. It is always
  produced and is the fallback when the store fails.
- `PlanResult.instacart_url` became `PlanResult.commerce`. The fail-closed rule is unchanged:
  only an `ok` plan may carry store results.
- The `INSTACART_API_KEY` secret became `KROGER_CLIENT_ID` and `KROGER_CLIENT_SECRET`, which are
  environment-only as ADR-011 requires. OAuth refresh tokens for the cart are kept in the OS
  keychain.
- Kroger keys, tokens and real responses are never committed until Kroger's developer terms
  are checked for redistribution. Fixtures stay hand-written until then.

### Consequences

- Good: the agent still takes a real-world action, and product matching yields a measurable
  product-match rate that reuses the FDC linker's scoring code.
- Good: a later store needs only a new adapter, with no pipeline change.
- Bad: Kroger has no shareable list link, so the dietitian hands over an exported list or
  fills a cart in her own account rather than sending the client a link.
- Bad: Kroger covers U.S. stores only.
- Rejected option 2: the agent takes no real action and the product-match metric is lost.
- Rejected option 3: it matches products but is not a store, so there is no cart or
  availability, and committed data would carry ODbL share-alike terms.

### Revisit when

Kroger closes its developer program or changes its terms, or Instacart reopens applications.
