
# NutriCart

NutriCart is an AI agent for dietitians. It turns a free-text client intake note into a
seven-day meal plan and a shopping list priced at a grocery store. Every plan is checked
against an allergen and diet knowledge graph and verified against USDA nutrient data
before the dietitian sees it. It is the term project for CAP 6938: AI Knowledge Systems
(UCF).

> **Research prototype, not a medical device.** NutriCart drafts plans for a registered
> dietitian to review. It works on synthetic data only and does not give medical advice.

## 1. Install (once, about 2 minutes)

You need **uv**, which also installs Python 3.12 for you. Nothing else is required: no GPU,
no database, no model download.

```bash
# macOS or Linux
curl -LsSf https://astral.sh/uv/install.sh | sh
# Windows (PowerShell)
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

Then, from this folder:

```bash
make install            # or, without make:  uv sync --frozen
```

## 2. Run the demo

```bash
make demo               # or:  uv run nox -s demo
```

Open http://localhost:8501. In the sidebar, choose a **Mode** and a **scenario**, select
**Review intake**, check the profile the model read from the note, then select
**Confirm profile and generate plan**.

| Mode | What it uses | When to choose it |
|---|---|---|
| **offline** | Recorded model replies, recorded nutrient data and an invented store. No network. | Always works, same result every time. |
| **cached** | Recorded model replies; live Kroger products and cart. | The scenarios with real store products. |
| **live** | The live model (Groq), FoodData Central and Kroger, with the keys in `.env`. | Your own notes. The free model quota can run out. |

The scenarios:

1. **Typical note:** a family week, matched to store products.
2. **Hidden allergen:** a milk allergy; the knowledge graph rejects recipes whose milk is
   hidden in cheddar, butter or whey, and shows the path for each.
3. **Conflicting constraints:** a clarifying question instead of a bad plan.
4. **Fault toggle:** injected rate limits and malformed replies, retried and recovered.
5. **Revision conversation:** use the suggestion chips in the conversation panel.

After planning, the **Review week** tab lets the dietitian revise the week in conversation
with the agent (for example "She doesn't eat tofu." or "Make Saturday lighter."), review
the flagged meals, and approve. **Shopping & export** then shows the shopping list matched
to store products. In cached or live mode, **Connect the client's Kroger account** signs in
on Kroger's own page and adds the approved list to that Kroger cart; no order is placed.
Offline, a simulated cart is used. In offline mode the conversation answers the scenario's
suggested requests from recordings; other free text needs live mode.

To start in a given mode: `NUTRICART_MODE=offline make demo` (or `cached`, `live`).

## 3. Other ways to run it

```bash
make plan NOTE=dev-001  # plan one benchmark note on the command line
make api                # REST API on http://127.0.0.1:8000, documented at /docs
make up                 # demo and API in Docker (needs Docker); make down stops them
```

The API answers `GET /v1/health`, `GET /v1/ready` and `POST /v1/plans` with the body
`{"note": "...", "answers": []}`. Its contract is in [`contract/openapi.json`](contract/openapi.json).

## 4. Check it and reproduce the results

Everything below runs offline from the recordings in `data/fixtures/`, without keys.

```bash
make check              # lint, strict type check and about 1,500 tests (a few minutes)
make reproduce          # the check, then every development-split result in the report
make grid               # the 3,120-profile safety stress test, judged by an independent checker
make report             # gather the newest run of each configuration into eval/reports/summary.md
```

The reported results, development and test, are in
[`eval/reports/summary.md`](eval/reports/summary.md), with a manifest per run in
`eval/reports/runs/`. The test split is evaluated once per configuration, so a second test
run of a configuration that is already on record is refused by design.

| Command | What it scores |
|---|---|
| `make eval` | The full system (A1) on the 40 development notes |
| `make ablations` | A1 to A7 on the development notes |
| `make faults` | A1 with 20% injected faults (rate limits, malformed replies) |
| `make components` | Hidden-allergen precision and recall; shopping-list F1 |
| `make ranking` | nDCG@10 and Recall@20 of the reranker |
| `make links` | Accuracy of the ingredient-to-USDA-food linkers |

`make help` lists every target. Without `make`, each target is one `uv run` command shown
in the `Makefile`.

## Configuration and keys

Settings live in [`config/base.yaml`](config/base.yaml); every value can be overridden with
an environment variable, each documented in [`.env.example`](.env.example). Keys are read
only from the environment or `.env`: `GROQ_API_KEY`, `FDC_API_KEY`, `KROGER_CLIENT_ID` and
`KROGER_CLIENT_SECRET`. Without keys NutriCart runs offline.

## How it works

The language model reads the note, asks clarifying questions, chooses revision actions and
words explanations, but never selects recipes or decides safety. Recipes are chosen by
dense retrieval, a knowledge-graph safety filter that fails closed on unknown ingredients, a
reranker with maximal marginal relevance, and portioning; a nutrient verifier checks every
day within 10% of the target, and a final safety re-check refuses any unsafe week. Code is
in `src/nutricart/`, the knowledge graph in `data/kg/`, recipes in `data/recipes/` and the
benchmark in `data/benchmark/` (see its [data card](data/benchmark/DATA_CARD.md)).

NutriCart is not affiliated with or endorsed by Kroger. Check each product's label for
allergens: a store product's recipe can differ from the ingredient NutriCart checked.

## License

Code is licensed under [MIT](LICENSE). Documentation and project data are licensed under
CC BY 4.0. Per-file licensing follows [REUSE](https://reuse.software/) (see `REUSE.toml` and
`LICENSES/`), and third-party attributions are in [NOTICE](NOTICE).
