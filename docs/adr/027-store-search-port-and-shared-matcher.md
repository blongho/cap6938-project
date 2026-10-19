# ADR-027: Stores only search; one matcher picks products; offline mode replays invented products

- Status: Accepted
- Date: 2026-10-19
- Refines: ADR-014 (the port's methods and the offline fixtures' shape) and ADR-022 (how its
  rules are enforced in code)

## Context and problem statement

Build step 7 builds the commerce step. ADR-014 sketched a `CommercePort` with
`match_products(items, location_id)` and `checkout(matches, idempotency_key)`, with offline
fixtures "in Kroger's response shape". Building it raised three questions:

- **Where matching lives.** If each store adapter chose its own products, a second store
  would copy the scoring. The implementation plan asks that matching reuse the linker's
  scoring, which is NutriCart logic, not store logic.
- **What the fixtures hold.** The middleware caches a port's typed result, as the FoodData
  Central fixtures do (`FoodSearchResult`), not the provider's raw HTTP body.
- **Where offline products come from.** Kroger's terms forbid keeping its responses
  (ADR-022), so nothing can be recorded. Offline products must be invented, and there must
  be enough of them to plan any note offline.

## Decision outcome

- **The port is a search.** `CommercePort` has `name` and
  `search(term, location_id, limit) -> ProductSearchResult`, which returns
  `StoreProduct(product_id, description, brand, size)` in the store's order. The optional cart
  (build step 13) will add a method then. `ManagedCommerce` runs every search through the
  middleware chain with a key over provider, term, location and limit.
- **One matcher for every store** (`shopping/match.py`).
  - **Name.** A product is a candidate only if its description, with the brand removed,
    contains every word of the item's name and scores at least `commerce.min_name_score`
    (0.4) with the linker's `score`.
  - **Product scoring.** Products are scored without the linker's "name comes first" term,
    and six extra words, not three, halve specificity, because stores write "Organic Long
    Grain White Rice" where FoodData Central writes "Rice, white, long-grain".
  - **Wrong forms.** A form the name does not ask for (powder, dried, frozen, light) costs
    0.45. Garlic powder is therefore never bought for garlic.
  - **Confidence.** Confidence is `0.7 * name + 0.3 * size fit`. Size fit is the share of
    the bought packages the week uses.
  - **Comparing sizes.** Sizes compare within weight, volume or whole pieces, and otherwise
    through the item's gram weight from the nutrient table. A can on the list is one can per
    package.
  - **Unmatched items.** An item without a candidate stays on the list, unmatched.
- **Kroger adapter** (`adapters/commerce/kroger.py`).
  - **Token.** A client-credentials token (scope `product.compact`) is held in memory and
    renewed 60 s before it expires. A 401 on search drops the token and is retryable, so the
    retry gets a new one.
  - **Errors.** Refused credentials are not retried.
  - **Registration.** It is registered under the `nutricart.commerce` entry point.
- **Offline products are invented and generated.**
  - `data/commerce/products.yaml` lists invented "Demo Market" products for every ingredient
    the library buys (173 terms). Some terms carry a wrong-form distractor.
  - Codegen renders them into `data/fixtures/commerce.search/`, one file per term, in the
    standard fixture format and keyed exactly as `ManagedCommerce` keys a search. A drift
    test fails when the two disagree, and a test fails when the catalogue misses an
    ingredient.
  - Product ids start with `demo-`, so no invented product can pass for a Kroger listing.
- **Commerce is never cached or recorded.**
  - The commerce chain gets a cache only in offline mode, where the cache is the committed
    fixtures.
  - Live and cached modes call the store every time and never fall back to fixtures.
  - `nox -s record` has no commerce target.
- **The fixtures hold the port's shape, not Kroger's.** The Kroger adapter's parsing of
  Kroger's JSON is tested with invented bodies in Kroger's documented shape.

### Considered options

1. **Search port plus a shared matcher, with invented products rendered by codegen.**
   Chosen.
2. **`match_products` per store, as sketched.** Rejected: each store would carry its own copy
   of the scoring.
3. **Hand-written fixture files keyed by hand.** Rejected: 173 hashed file names cannot be
   written or reviewed by hand, and a changed default would silently orphan them.
4. **Fixtures as raw Kroger JSON replayed below the adapter.** Rejected: the middleware
   caches typed port results everywhere else, and it would need a second fixture mechanism.

### Consequences

- Good: a second store needs only a search adapter and an entry point.
- Good: any note plans offline with store matches, and the matcher's choices are visible in
  the demo.
- Bad: offline confidence reflects invented descriptions, not real ones. The thresholds are
  calibrated on that catalogue and must be checked again in the product-match audit (build
  step 13).
- Bad: the fixtures are keyed to the default location (none) and search limit (10). Offline
  runs with other values find no fixtures and degrade to the list alone.

### Standards followed

- Kroger Developer Terms of Service §§4, 5e and 6, as ADR-022 reads them.
- OAuth 2.0 client-credentials grant (RFC 6749 §4.4).

### Revisit when

Revisit this decision when the cart is built (step 13), when a second store is added, or when
the product-match audit shows that the thresholds need recalibrating.
