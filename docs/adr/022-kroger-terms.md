# ADR-022: What Kroger's API terms require of the commerce step

- Status: Accepted
- Date: 2026-10-19
- Refines: ADR-014
- Source: Kroger Developer Terms of Service, last modified 2019-04-09, read 2026-10-19

## Context and problem statement

ADR-014 chose Kroger for product matching and left one task open: read the developer terms
before building the adapter or committing any Kroger response. The terms are now read. This
record lists what they require of NutriCart and how the design meets each requirement. It is
a conservative engineering reading, not legal advice.

## Decision outcome

| Terms | Requirement | NutriCart does |
|---|---|---|
| §4b | Developer credentials stay confidential and "may not be embedded in open source projects" | Keys come only from the environment, as now. The secret scan runs in pre-commit and CI. |
| §5e | No databases or permanent copies of API content. Cached copies last no longer than the cache header allows. No distributing or publicly displaying content to third parties. | Real Kroger responses are never committed. Offline fixtures are hand-written in Kroger's response shape. `nox -s record` never records commerce calls. |
| §5e, §8b | Cached copies end with the cache header, and are deleted when access ends | The first adapter does not cache Kroger responses: commerce calls carry no cache key. Caching may come later only if the adapter honours the response's cache headers. |
| §5e | Do not misrepresent the source of content | No fixture fallback for commerce in live mode, because a hand-written product shown as a live match would misrepresent the source. A failed live call degrades to "store matching unavailable" plus the downloadable list (user journey D). |
| §5e | No distribution to third parties | The CSV and printable export carry NutriCart's own list items and at most a product identifier. Product descriptions and images stay in the app and in the user's own Kroger cart. |
| §4a | No use where the API's use or failure could lead to personal injury | Kroger data never feeds a safety decision; the knowledge graph decides. Every matched product is shown with "Check the product label for allergens", because a store product's recipe can differ from the generic ingredient that was checked. |
| §6a, §6b, §6c | No implied partnership or endorsement; Kroger brand features only as the terms and API documentation allow; display any attribution the documentation requires | No Kroger logos. The README, and the UI wherever store matches appear, say: "Uses the Kroger public API. Not affiliated with or endorsed by Kroger." |
| §4a | Do not offer an API client that works substantially like Kroger's APIs | NutriCart's API offers planning, never a general product search |
| §4a (HIPAA), §7 | No protected health information sent to Kroger | Only generic ingredient names and a store location id are sent. All client data is synthetic, and none of it reaches Kroger. |
| §3d, §5c | A privacy policy for the API client; a user's non-public content is never shown to others | The optional cart step (OAuth) is enabled only after a privacy statement exists. The user's cart is never shown to anyone else, and tokens stay in the OS keychain. |
| §2d | Respect documented usage limits | The commerce rate limit lives in configuration, set at or below Kroger's documented limit |
| §5e | No permanent copies, including in evaluation | The product-match audit (n = 30) keeps aggregate rates and NutriCart's own match labels, never product content. Raw responses stay local and are deleted after the audit. |
| §10a | The terms may change | Re-read the terms before the evaluation runs (build step 12) and before any public release |

### Consequences

- Good: the commerce step can be built and evaluated within the terms, and the repository
  stays free of Kroger content.
- Bad: the offline demo shows invented products, and a live outage shows no products at all.
  Both are labelled.
- Bad: the client's export does not list product names. The dietitian sees them in the app,
  and the client sees them in their own cart.

### Revisit when

Kroger's API documentation states attribution or caching rules that permit more, the terms
change, or the project becomes public.
