<!--
SPDX-FileCopyrightText: 2026 Longho Bernard
SPDX-License-Identifier: CC-BY-4.0
-->

# ADR-037: Parallel store searches, and reusing a session's matches for unchanged items

- Status: Accepted
- Date: 2026-10-19
- Refines: ADR-022 (Kroger's terms) and ADR-027 (the shared matcher)

## Context and problem statement

A live plan took 79 s, 77 s of it store matching: one search per list item, one at a time,
at the configured 1 search per second. Every revision searched the whole list again, so a
swap took as long as a plan. Kroger documents a daily quota (10,000 product calls) and no
per-second limit; 30 searches at 10 per second, 8 at a time, all returned 200.

Two remedies were proposed: searching only once, at approval, or searching in parallel.
Neither alone works. The limiter, not the order of the searches, set the pace, so parallel
searches at 1 per second still take 75 s. Searching at approval makes approval itself slow,
and leaves the dietitian reviewing a plan without products or prices.

## Decision outcome

- **Raise the commerce rate to 10 per second, burst 10.** A plan still uses about one call
  per list item, so the daily quota allows about 130 plans.
- **Search in parallel,** up to `commerce.max_concurrent_searches` (8) at once, and never
  more than the rate per second: more would only queue in the limiter until it refuses one.
  Each search runs in a copy of the caller's context, so its span joins the run's trace.
- **Reuse a session's matches.** A re-plan passes the current version's store result to the
  matcher, and an item with the same name, amount, unit and section keeps its match without
  a search. This is not a cache in ADR-022's sense: nothing outlives the session, and the
  reused matches are the ones the session already holds as its previous version.

### Consequences

- Good, measured live on dev-001: a plan in 8.1 s (store matching 7.7 s) instead of 79 s, and
  a swap in 1.5 s with 15 searches instead of 81.
- Bad: a reused match keeps the price it had when first searched, minutes earlier.
- Bad: a slower configured rate makes matching sequential again, as before.

### Revisit when

Kroger documents a per-second limit, or the daily quota becomes the constraint.
