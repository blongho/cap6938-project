# ADR-018: Groq models for parsing and explanation: gpt-oss-20b and gpt-oss-120b

- Status: Proposed (needs the author's confirmation)
- Date: 2026-10-18
- Resolves: the Groq model item in implementation plan §12

## Context and problem statement

The LLM parses intake notes, phrases clarifying questions and writes the grounded
explanation. It never selects recipes or makes safety decisions (ADR-001). Ablation A5 compares
a small and a large model on these tasks. The `ollama` provider is meant to run the same model
family locally (plan §13). The project plan assumed Llama models on Groq.

On 2026-10-18, Groq's API was queried with the project's key (`GET /openai/v1/models`). The list
it returned had no Llama chat model, only the Llama Prompt Guard classifiers. Groq's
deprecations page explains why: `llama-3.1-8b-instant` and `llama-3.3-70b-versatile` were shut
down on 2026-08-16. It names `openai/gpt-oss-20b` and `openai/gpt-oss-120b` as their
replacements. Groq's models page still listed both Llama models, so it is not a reliable
source; the API's model list is. The chat models the API returned were:

- `openai/gpt-oss-20b`
- `openai/gpt-oss-120b`
- `openai/gpt-oss-safeguard-20b`
- `qwen/qwen3.8-27b`
- `allam-2-7b`

## Considered options

1. `openai/gpt-oss-20b` as the small model and `openai/gpt-oss-120b` as the large one.
2. `qwen/qwen3.8-27b` paired with one of the gpt-oss models.
3. Wait for Llama models to return to the account.

## Decision outcome

Option 1.

- The two models are one family in two sizes, so A5 measures size rather than a change of
  family.
- Both support Groq's strict structured outputs, which constrain decoding to the
  `ClientProfile` JSON schema. Pydantic still validates every reply, because LLM output is
  untrusted.
- The weights are open under Apache-2.0, so the `ollama` provider can run `gpt-oss:20b`
  locally. The 120B model is too large for most laptops, so local runs use the small model
  only.
- Groq lists both as production models and names them as the replacements for the retired
  Llama models. Neither appears on the deprecations page.
- Prices for cost reporting come from Groq's models page on 2026-10-18. Per million input and
  output tokens: gpt-oss-20b costs $0.075 and $0.30, and gpt-oss-120b costs $0.15 and $0.60.
  The prices go into config next to the pinned model ids when the parser lands in build
  step 4.
- Temperature is 0. Reasoning effort defaults to low and is configurable.
- Development costs nothing. On 2026-10-18 the project's key had Groq's free-plan limits, as
  reported in the response headers: 1,000 requests a day and 8,000 tokens a minute, per
  model. Groq's rate-limit page adds 200,000 tokens a day. That covers building, the dev split
  and recording the demo fixtures. It is too slow for the full test-set evaluation, which is
  estimated at about 10 million tokens. That run needs either Groq's paid plan, estimated at a
  few dollars, or the local `ollama` provider with its results reported separately. The choice
  is made at build step 12. The prices above feed the cost-per-plan metric either way.

### Consequences

- Good: the LLM's license becomes Apache-2.0 instead of the Llama Community License, which
  removes the "Built with Llama" question.
- Bad: these are reasoning models. Their reasoning tokens are billed as output tokens, so cost
  and latency are higher than for a non-reasoning model of the same size. A low reasoning
  effort limits this, and the trace records tokens for every call.
- Bad: a hosted model is not bit-for-bit deterministic, even at temperature 0. Reproducibility
  already relies on replayed fixtures (ADR-008), not on the provider.
- On acceptance, two other documents change to match: the LLM row of the license table in
  project plan §10, and the Llama acknowledgement planned in NOTICE.

Option 2 was rejected because A5 would compare two families as well as two sizes. Option 3 was
rejected because build step 4 needs a live model now.

### Revisit when

Groq deprecates either model, or prices change before the evaluation runs in build step 12.
