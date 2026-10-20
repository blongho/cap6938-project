<!--
SPDX-FileCopyrightText: 2026 Longho Bernard
SPDX-License-Identifier: CC-BY-4.0
-->

# ADR-045: The fault scenario: scripted faults, offline faults in front of the fixtures, and a toggle above the environment

- Status: Accepted
- Date: 2026-10-20
- Refines: ADR-019 (modes and fallback); implements demo scenario 4 (PROJECT_PLAN.md §7)

## Context and problem statement

Scenario 4 shows an injected HTTP 429 and a malformed reply being retried and recovered. The
fault injector already existed, inside the retry layer, but three things stopped the scenario
from working:

1. Faults were drawn at random, so whether a run showed a recovery or a failure depended on
   the seed. A demo has to show the same thing every time.
2. The cache sits above the retry layer. Offline, every call is a cache hit on the committed
   fixtures, so no call ever reached the injector.
3. The demo's toggle loaded its settings as an override file, and the environment outranks
   override files. A local `.env` that lists the fault variables, as one copied from
   `.env.example` does, silently turned the toggle off.

## Decision outcome

1. **A fault script.** `faults.script` lists faults raised by the first calls of every run to
   each targeted port, in order, before the probabilities apply. It restarts whenever a new
   run id begins, so one cached service shows the same recovery on every run. Evaluation
   fault runs keep using the seeded probabilities.
2. **Offline, faults stand in front of the fixtures.** With faults on in offline mode, the
   chain is `tracing → rate limit → retry → faults → cache`: the fixtures take the place of
   the live service. A cache hit still costs nothing in every other case.
3. **Forced settings files.** `load_settings(forced=...)` merges files above the environment,
   for a choice made explicitly at run time, as the `mode` argument already was. The toggle
   loads `ui.fault_config` (`config/faults/demo.yaml`) this way. Ablation files stay below
   the environment.
4. **The demo's file** targets the model and the store with `[rate_limit, malformed]`. With
   three attempts per call, the third attempt succeeds. A test checks that the script is
   shorter than the attempt budget.
5. **The page** turns the toggle on when scenario 4 is picked, and the Trace tab lists each
   injected fault and retry, with whether its call recovered.

### Consequences

- Good: scenario 4 runs offline, in about 3 s more than scenario 1, and shows the same four
  faults and four retries every time (`tests/e2e/test_scenarios.py`, `tests/e2e/test_demo.py`).
- Good: the precedence rule now has one exception, and it is named: an explicit choice beats
  the environment.
- Bad: a run with offline faults reads the fixtures below the retry layer, so its trace shows
  cache hits inside retried calls. That ordering exists only while faults are on.

### Alternatives rejected

- **Pick a seed that happens to recover.** A probability change or a new call would change
  the outcome without warning.
- **Move the cache below the retry layer always.** Every cache hit would pay the rate limiter
  and be retried for nothing.
- **Tell users to remove the fault variables from `.env`.** The toggle would still fail
  silently for anyone who did not read the note.

### Revisit when

A second scripted scenario needs a different script per port, or the fault runs of build
step 12 need per-run scripts.
