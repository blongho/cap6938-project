# ADR-019: Live services by default, with the offline demo as the fallback

- Status: Accepted
- Date: 2026-10-19
- Changes: implementation plan §6 ("The demo defaults to `offline`") and project plan §7
- Keeps: CLAUDE.md rule 3 (offline mode works from a fresh clone with no keys)

## Context and problem statement

Until now the default mode was `offline`: every run replayed committed fixtures, and the live
services were used only when a mode was chosen explicitly. The author decided that
development should use the live system by default, with the offline demo as the fallback.

Two guarantees had to survive the change. A fresh clone with no keys must still run the demo
on Linux, macOS and Windows. A demo must also survive a provider outage, such as Groq's free
plan returning HTTP 429, without showing an error.

## Considered options

1. Default to `live`. Fall back to `offline` at startup when the live keys are missing and
   no mode was asked for. At run time, answer from the committed fixtures when a live call
   still fails after its retries.
2. Default to `live` and fail at startup without keys.
3. Keep `offline` as the default and document how to switch.

## Decision outcome

Option 1.

**At startup.** `config/base.yaml` sets `mode: live`. If the live profile's required keys
are missing or are placeholders, and the mode came from that default rather than from an
argument, `NUTRICART_MODE` or `.env`, loading switches to `offline`. The service logs
`mode.fallback` with the requested mode and the names of the missing variables, never their
values. An explicitly requested mode never falls back: a missing key still stops startup with
the variable's name, so a typo in a key cannot silently turn a live evaluation run into a
replay.

**At run time.** A fixture-fallback layer sits in the middleware chain between the cache and
the rate limiter (`tracing → cache → fallback → rate limit → retry → faults → adapter`). It
acts only after retries have given up, and only on failures that concern availability:
timeouts, rate limits, server errors and malformed replies. A refusal, such as a rejected
key, is never hidden. The fixture must answer the identical request, because its key is a
digest of everything that shapes the reply. The span records `nutricart.fallback` and a
`fallback.fixture` event, so the trace panel and the evaluation can tell a fallback from a
live answer. `NUTRICART_CACHE__FIXTURE_FALLBACK` turns the layer off; fault-injection runs
must turn it off, or recovered faults would be counted twice.

**Consistency checks.** Live and cached modes reject `cache.policy: read_only`, which would
make every call a cache miss. Recording fixtures requires `cache.policy: read_write`.

**Docker.** Compose passes the four keys from the shell or `.env` and leaves
`NUTRICART_MODE` empty unless it is set, so the container runs live with keys and offline
without them. The image now includes `data/fixtures/`.

### Consequences

- Good: development exercises the real providers by default, so integration problems show up
  early.
- Good: a fresh clone, CI and the container without keys still run offline, unchanged.
- Good: a live demo survives an outage for every request that was recorded.
- Bad: every development run spends provider quota, about 1,100 tokens per parse on Groq.
  `cached` mode avoids repeat calls.
- Bad: the startup mode now depends on whether keys are present. The `mode.fallback` log line
  and an explicit `NUTRICART_MODE` make it predictable.
- Bad: a fallback serves a reply recorded earlier, not a fresh one. The trace marks it.

### Revisit when

The evaluation runs (build step 12) need a different default, or a provider's free plan
changes enough that live-by-default becomes impractical.
