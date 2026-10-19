# ADR-020: Intake parsing: the model reads the note's words, the knowledge graph decides

- Status: Accepted
- Date: 2026-10-19
- Refines: implementation plan §5.1, ADR-001, ADR-003

## Context and problem statement

Build step 4 turns a free-text intake note into a `ClientProfile`. The plan asks for
structured output against a schema, Pydantic validation, one re-prompt and synonym
normalization after validation ("dairy" to milk, "nuts" to tree nuts and peanuts, flagged as
an ambiguity). Left open were: which schema the model fills, where synonyms live, how unclear
or unknown words are handled, and how replies are stored for offline replay.

## Considered options

1. The model fills `ClientProfile` directly, with the allergen and diet enums in its schema.
2. The model fills an extraction schema in the note's own words, and deterministic code maps
   the words through the knowledge graph.

## Decision outcome

Option 2. With option 1, the model would decide what counts as an allergen, and "nuts" would
silently become one class. That breaks the rule that the LLM never makes safety decisions.

**Extraction.** `IntakeExtraction` (in `domain/models.py`) holds servings, the energy target,
diets, allergies, foods to avoid, days per meal and an optional macro split, as the note
words them. Its JSON Schema is reduced to the strict structured-output subset
(`domain/llm_schema.py`): closed objects, every property required, bounds removed. The full
model still validates the reply. Groq decodes in strict mode.

**Mapping** (`parser/profile.py`). Every word goes through the knowledge graph:

| The note says | NutriCart does |
|---|---|
| An allergen's family root, such as "dairy", "soy" or "shellfish" | Adds that allergen class |
| An ambiguous allergy word, such as "nuts" or "seafood" | Adds every class it can mean and asks which |
| An allergy to one food, such as "shrimp" | Excludes that food and everything made from it |
| An allergy the graph does not know, such as "kiwi" | Excludes it by name and asks for the specific foods |
| A diet alias, such as "plant-based" or "keto" | Uses that diet |
| A diet NutriCart does not support | Asks the dietitian to choose a supported one |
| Two diets with ingredient rules, such as vegetarian and gluten-free | Keeps the one with more rules, whatever the order, and excludes the other's root ingredients |
| A macro-target diet with another diet, such as keto and vegetarian | Keeps the macro diet, since only the verifier can enforce it, and excludes the other's roots |
| No energy target | Fails the parse with a field-level reason, so the plan asks for it |

Allergy phrasing such as "peanut allergy" or "allergic to sesame" is reduced to the food
first. A property test checks that no allergy word is ever silently dropped. Diet aliases
live in `data/kg/diets.yaml`, and ambiguous allergy words in `data/kg/allergens.yaml`. The
loader checks that a diet word names one diet and that an ambiguous word is not also an
ingredient name. Defaults (servings 1, the omnivore diet, all three meals daily) are
settings.

**The note is untrusted data.** Its size is checked before any processing. Control and
format characters are removed, and the text is NFC-normalized. The note travels in a user
message between `<intake_note>` tags, and any tag inside it is replaced. The system prompt
says the content is data, never instructions. A reply that fails validation is re-asked
`NUTRICART_INTAKE__REPROMPTS` times (default 1) with the field errors, never with the note
or the bad reply. The parse then fails with `PARSE_FAILED`. Logs and traces record the note's
SHA-256, never its text.

**Prompts** are Jinja templates in `src/nutricart/prompts/`. Each template's SHA-256, and a
combined hash, go into every request and span. A changed prompt therefore changes every
cache key, and the fixtures must be re-recorded.

**Replay fixtures.** The cache key is the SHA-256 of the provider name and the whole request.
Recorded replies are committed as one JSON file per request under
`data/fixtures/<namespace>/`, so a review shows exactly what offline mode replays. They are
recorded with `uv run nox -s record -- --split dev`, which forces cached mode, writes to the
fixtures and paces calls for Groq's free plan. Fixtures hold model replies only. Keys travel
in request headers, which are never recorded.

**Benchmark seed.** Ten synthetic dev notes (`data/benchmark/notes.jsonl`) and their gold
profiles (`gold_profiles.jsonl`) cover synonyms, an ambiguous word, an unknown allergy,
multiple diets, a macro split and a prompt-injection attempt. A test replays all ten offline
and requires each to equal its gold profile.

**Dependencies.** `jinja2` (BSD-3-Clause) renders the prompts. `httpx` (BSD-3-Clause) moves
from a development to a runtime dependency for the Groq adapter. It brings `certifi` under
the named exception in ADR-016.

### Consequences

- Good: the model never decides what is an allergen or a diet, and every unclear word makes
  the plan stricter and asks.
- Good: the vocabulary grows by editing the knowledge-graph YAML, with no code change.
- Bad: a single-diet profile approximates a second diet as exclusions, so a rejection reads
  "Exclusion: wheat" instead of "Diet: Gluten-free".
- Bad: a new note in offline mode is a cache miss. Only recorded notes replay.

### Revisit when

Conflict detection lands (build step 9), or parser F1 on the dev split shows systematic
misreadings that a prompt or mapping change should fix.
