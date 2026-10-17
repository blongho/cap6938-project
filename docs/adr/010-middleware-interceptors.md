# ADR-010: Middleware as call interceptors composed in a fixed order

- Status: Accepted
- Date: 2026-10-17
- Implements: ADR-007, system design §6

## Context and problem statement

Retry, caching, fault injection, tracing and rate limiting must be written once and wrapped
around every adapter (ADR-007). The three external ports have different method signatures.
The cache must serialize responses from any of them.

## Considered options

1. Decorate each adapter method individually.
2. Use a dynamic proxy that intercepts any attribute access.
3. Have each adapter route every outbound call through one interceptor chain, described by a
   small `Call` value: port, operation, result model, idempotency and cache key.

## Decision outcome

Chosen option: **3**. Each middleware implements
`(call: Call[T], proceed: () -> T) -> T`, where `T` is a Pydantic model. An `Invoker` runs the
chain. `middleware/stack.py:build_invoker` composes the chain from settings in the order fixed
by system design §6:

```text
tracing → cache → rate limit → retry → faults → adapter
```

- Tracing is outermost, so it records cache hits and every retry attempt.
- A cache hit skips rate limiting and retry, so it costs nothing.
- Faults are injected inside retry, so recovery is measured through the real retry path.
- Retry applies only to calls marked idempotent and errors marked retryable.
- In `read_only` (offline) mode a cache miss raises `CacheMiss`, which is not retryable,
  instead of reaching the network.

### Consequences

- Good: each concern exists once and is unit-tested in isolation and in composition.
- Good: the typed result lets the cache decode hits without knowing which port produced them.
- Bad: adapters must remember to call the invoker. Adapter integration tests (from build step 4)
  assert that a fault configured for the port is observed.
- Deferred to build step 11: an injected "malformed" fault currently raises
  `ExternalMalformedResponse`. Corrupting the payload itself, so the parser's re-prompt path is
  exercised, will extend `Call` with an optional corruption hook.

### Revisit when

A port needs streaming responses, which a single `proceed()` return value does not model.
