# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Layered, validated settings.

Precedence, lowest to highest::

    config/base.yaml → config/profiles/<mode>.yaml → override files (ablations)
    → .env file → process environment → explicit arguments (the mode, forced files)

``base.yaml`` holds every default, so it is the one place a tunable is defined. Any value can
be overridden with ``NUTRICART_<SECTION>__<FIELD>`` without a code change. Secrets are read
only from the environment, as ``SecretStr``, and are rejected if they appear in a YAML file.

The default mode calls live services. When their keys are missing and no mode was asked for
explicitly, loading falls back to offline mode, so a fresh clone still runs with no keys. An
explicitly requested mode never falls back: a missing key then stops startup.
"""

import hashlib
import json
import math
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Final, Literal, Self, get_args

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    SecretStr,
    TypeAdapter,
    ValidationError,
    model_validator,
)
from pydantic_settings import (
    BaseSettings,
    DotEnvSettingsSource,
    EnvSettingsSource,
    SettingsConfigDict,
)

from nutricart.domain.errors import ConfigError, validation_messages
from nutricart.domain.models import (
    CachePolicy,
    CheckerName,
    FaultKind,
    FdcDataType,
    HttpsUrl,
    LibraryName,
    MealType,
    Mode,
    ServiceName,
    SystemName,
)
from nutricart.domain.vocabulary import Diet
from nutricart.yamlio import read_mapping

ENV_PREFIX: Final = "NUTRICART_"
ENV_NESTED_DELIMITER: Final = "__"
ROOT_ENV_VAR: Final = "NUTRICART_ROOT"
SecretName = Literal["GROQ_API_KEY", "FDC_API_KEY", "KROGER_CLIENT_ID", "KROGER_CLIENT_SECRET"]
_SECRET_FIELDS: Final[Mapping[SecretName, str]] = {
    "GROQ_API_KEY": "groq_api_key",
    "FDC_API_KEY": "fdc_api_key",
    "KROGER_CLIENT_ID": "kroger_client_id",
    "KROGER_CLIENT_SECRET": "kroger_client_secret",
}
# Values people paste from examples; treating them as missing stops a boot with a fake key.
_INVALID: Final = "The configuration is invalid. Each entry in errors names a field or file."
_PLACEHOLDER_SECRETS: Final = frozenset(
    {"", "changeme", "change-me", "replace-me", "your-key-here", "xxx", "todo"}
)
_FALLBACK_MODE: Final[Mode] = "offline"

Probability = Annotated[float, Field(ge=0.0, le=1.0)]
PositiveFloat = Annotated[float, Field(gt=0.0, allow_inf_nan=False)]
NonNegativeFloat = Annotated[float, Field(ge=0.0, allow_inf_nan=False)]
PositiveInt = Annotated[int, Field(ge=1)]
Price = Annotated[Decimal, Field(ge=0, allow_inf_nan=False)]
ReasoningEffort = Literal["low", "medium", "high"]


class Section(BaseModel):
    """Base for settings sections: unknown keys are typos, so they fail at startup."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class PathSettings(Section):
    """Locations relative to the project root unless absolute."""

    data_dir: Path
    kg_dir: Path
    fixtures_dir: Path
    cache_db: Path
    traces_dir: Path
    index_dir: Path
    models_dir: Path
    runs_dir: Path
    reports_dir: Path


class CacheSettings(Section):
    """Response cache behaviour; offline mode is read-only by definition.

    Attributes:
        record_fixtures: Store new responses in the committed fixtures instead of the local
            cache. Used to record what offline mode replays.
        fixture_fallback: When a live call still fails after its retries, answer from the
            committed fixtures if they hold a response to the same request.
    """

    policy: CachePolicy
    busy_timeout_s: PositiveFloat
    record_fixtures: bool
    fixture_fallback: bool


class RetryPolicy(Section):
    """Bounded exponential backoff with full jitter, applied to idempotent calls only."""

    max_attempts: Annotated[int, Field(ge=1, le=10)]
    base_delay_s: PositiveFloat
    max_delay_s: PositiveFloat

    @model_validator(mode="after")
    def _ceiling_above_base(self) -> Self:
        if self.max_delay_s < self.base_delay_s:
            raise ValueError("max_delay_s must be at least base_delay_s")
        return self


class RateLimitPolicy(Section):
    """A token bucket for one outbound port."""

    rate_per_s: PositiveFloat
    burst: PositiveInt
    max_wait_s: NonNegativeFloat


class RateLimits(Section):
    """Outbound rate limits, one bucket per port."""

    llm: RateLimitPolicy
    nutrients: RateLimitPolicy
    commerce: RateLimitPolicy

    def for_service(self, service: ServiceName) -> RateLimitPolicy:
        """Return the policy for one port."""
        policies: Mapping[ServiceName, RateLimitPolicy] = {
            "llm": self.llm,
            "nutrients": self.nutrients,
            "commerce": self.commerce,
        }
        return policies[service]


class FaultPolicy(Section):
    """Fault injection for evaluation and the demo's fault toggle.

    ``script`` lists faults raised by the first calls of every run to each targeted port, in
    order, before the probabilities apply. It makes the demo's fault scenario show the same
    recovery every time; evaluation runs use the probabilities.
    """

    enabled: bool
    services: frozenset[ServiceName]
    script: Annotated[tuple[FaultKind, ...], Field(max_length=10)]
    p_timeout: Probability
    p_rate_limit: Probability
    p_server_error: Probability
    p_malformed: Probability
    retry_after_s: NonNegativeFloat

    @model_validator(mode="after")
    def _probabilities_fit(self) -> Self:
        total = self.p_timeout + self.p_rate_limit + self.p_server_error + self.p_malformed
        if total > 1.0 and not math.isclose(total, 1.0):
            raise ValueError("fault probabilities must sum to at most 1")
        return self


class TracingSettings(Section):
    """OpenTelemetry spans exported as JSONL under ``paths.traces_dir``.

    Attributes:
        enabled: Whether spans are recorded at all.
        recent_traces: Runs whose spans are also kept in memory, newest first, so an
            interface can show a run's steps without reading the trace files.
    """

    enabled: bool
    recent_traces: Annotated[int, Field(ge=0, le=1000)]


class LoggingSettings(Section):
    """Structured JSON logging."""

    level: Literal["DEBUG", "INFO", "WARNING", "ERROR"]


class ApiSettings(Section):
    """HTTP interface. Binds to loopback unless explicitly overridden (e.g. in a container)."""

    host: Annotated[str, Field(min_length=1)]
    port: Annotated[int, Field(ge=1, le=65535)]
    cors_origins: tuple[str, ...]
    rate_limit_per_minute: PositiveInt
    rate_limit_burst: PositiveInt
    rate_limit_max_clients: PositiveInt
    max_body_bytes: PositiveInt
    docs_enabled: bool
    healthcheck_timeout_s: PositiveFloat


class UiSettings(Section):
    """The Streamlit demo. Binds to loopback unless explicitly overridden (e.g. in a container).

    Attributes:
        host: Interface the server binds to.
        port: Port the server listens on.
        public_address: The host name people browse to. Streamlit checks requests against it,
            and setting it stops Streamlit from looking up the machine's public address with
            a third-party service at startup.
        healthcheck_timeout_s: How long the container health check waits.
        fault_config: The override file the fault toggle loads, relative to the root.
    """

    host: Annotated[str, Field(min_length=1)]
    port: Annotated[int, Field(ge=1, le=65535)]
    public_address: Annotated[str, Field(min_length=1)]
    healthcheck_timeout_s: PositiveFloat
    fault_config: Path


class HttpSettings(Section):
    """Outbound HTTP. A host outside the allowlist is rejected at startup."""

    allowed_hosts: frozenset[Annotated[str, Field(min_length=1)]]


class TokenPrice(Section):
    """US dollars per million tokens, used only to report cost."""

    input: Price
    output: Price


class LlmSettings(Section):
    """The language model that parses notes and writes explanations."""

    provider: Annotated[str, Field(min_length=1)]
    model: Annotated[str, Field(min_length=1)]
    temperature: Annotated[float, Field(ge=0.0, le=2.0)]
    max_tokens: PositiveInt
    reasoning_effort: ReasoningEffort | None
    timeout_s: PositiveFloat
    prices_per_million_usd: dict[str, TokenPrice]

    @model_validator(mode="after")
    def _model_is_priced(self) -> Self:
        if self.model not in self.prices_per_million_usd:
            raise ValueError(f"prices_per_million_usd has no entry for {self.model}")
        return self

    @property
    def price(self) -> TokenPrice:
        """The price of the configured model."""
        return self.prices_per_million_usd[self.model]


class GroqSettings(Section):
    """The Groq provider, an OpenAI-compatible chat-completions API."""

    base_url: HttpsUrl


class IntakeSettings(Section):
    """Limits on intake notes, and the defaults used when a note leaves something out."""

    max_note_bytes: PositiveInt
    reprompts: Annotated[int, Field(ge=0, le=3)]
    default_servings: Annotated[int, Field(ge=1, le=8)]
    default_diet: Diet
    default_meal_slots: dict[MealType, Annotated[int, Field(ge=0, le=7)]]
    energy_floor_kcal: dict[Literal["male", "female"], Annotated[int, Field(ge=800, le=3000)]]
    max_clarification_rounds: Annotated[int, Field(ge=1, le=10)]


class FdcSettings(Section):
    """USDA FoodData Central, the default nutrient source."""

    base_url: HttpsUrl
    timeout_s: PositiveFloat


class HybridLinkerSettings(Section):
    """The hybrid linker's weights (ADR-047), tuned on the dev gold links only.

    Attributes:
        lexical_weight: Weight of the words' match, with the form preference.
        semantic_weight: Weight of the embeddings' cosine.
        prior_weight: Weight of the data type's prior.
        data_type_priors: Each data type's prior, from 0 to 1; one not listed gets 0.
        min_score: Lowest score kept as a candidate.
    """

    lexical_weight: Annotated[float, Field(ge=0.0, le=1.0)]
    semantic_weight: Annotated[float, Field(ge=0.0, le=1.0)]
    prior_weight: Annotated[float, Field(ge=0.0, le=1.0)]
    data_type_priors: dict[FdcDataType, Probability]
    min_score: Annotated[float, Field(ge=0.0, le=1.0)]


class NutritionSettings(Section):
    """Linking ingredients to foods, converting units, and checking plans against targets.

    Attributes:
        source: Registered nutrient-source name.
        data_types: FoodData Central data types the linker searches, most preferred first.
        search_limit: Candidates fetched per search.
        min_link_score: Lowest linker score accepted; below it an ingredient is unlinked.
        candidates_tried: Complete candidates fetched per ingredient while looking for one
            whose portions weigh every unit the recipes use.
        piece_portions: Words of a food's portion names tried in order to weigh one "piece",
            such as "medium" for "medium (3" dia)". The ingredient's own name words, as in
            "1 leek", are tried after them.
        energy_tolerance_pct: Allowed deviation of a day's energy from its target.
        macro_tolerance_pct: Allowed deviation of each macronutrient from its target grams.
        low_energy_kcal: A daily target below this is planned, with a warning to check it.
        slot_energy_shares: Share of a day's energy each meal slot carries.
        serving_kcal: Plausible energy of one serving per meal type, as [low, high].
        linker: Which linker builds the nutrient table: ``naive`` (words only, step 6),
            ``hybrid`` (step 10), or ``cascade``, the naive one with the hybrid one for what
            it cannot link (ADR-047).
        hybrid: The hybrid linker's weights.
    """

    source: Annotated[str, Field(min_length=1)]
    data_types: tuple[FdcDataType, ...] = Field(min_length=1)
    search_limit: Annotated[int, Field(ge=1, le=200)]
    min_link_score: Probability
    candidates_tried: Annotated[int, Field(ge=1, le=10)]
    piece_portions: tuple[Annotated[str, Field(min_length=1)], ...] = Field(min_length=1)
    energy_tolerance_pct: Annotated[float, Field(gt=0.0, le=50.0)]
    macro_tolerance_pct: Annotated[float, Field(gt=0.0, le=50.0)]
    low_energy_kcal: Annotated[int, Field(ge=0, le=4000)]
    slot_energy_shares: dict[MealType, Probability]
    serving_kcal: dict[MealType, tuple[PositiveInt, PositiveInt]]
    linker: Literal["naive", "hybrid", "cascade"]
    hybrid: HybridLinkerSettings

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        meal_types = set(get_args(MealType))
        for name, table in (
            ("slot_energy_shares", self.slot_energy_shares),
            ("serving_kcal", self.serving_kcal),
        ):
            if set(table) != meal_types:
                raise ValueError(
                    f"{name} must give every meal type: {', '.join(sorted(meal_types))}"
                )
        total = sum(self.slot_energy_shares.values())
        if total > 1.0 and not math.isclose(total, 1.0):
            raise ValueError("slot_energy_shares must sum to at most 1")
        if any(low >= high for low, high in self.serving_kcal.values()):
            raise ValueError("each serving_kcal range must be [low, high] with low below high")
        return self


class EmbeddingSettings(Section):
    """The sentence-embedding model that builds the committed recipe index.

    Attributes:
        model: The model's name as fastembed knows it.
        repository: The Hugging Face repository holding its ONNX files.
        revision: The repository commit to download, so every build uses the same weights.
        query_prefix: Text put before each query, followed by a space, as the model's
            authors recommend for retrieval. Empty means no prefix.
        batch_size: Texts embedded per batch.
    """

    model: Annotated[str, Field(min_length=1)]
    repository: Annotated[str, Field(min_length=1)]
    revision: Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]
    query_prefix: str
    batch_size: PositiveInt


class PlanningSettings(Section):
    """Choosing, portioning and repairing a week of recipes.

    Attributes:
        retrieval_k: Candidates retrieved per meal slot before the safety filter.
        mmr_lambda: Weight of relevance against variety when picking recipes (1 ignores
            variety).
        scale_min: Smallest portion scale, as a multiple of one serving.
        scale_max: Largest portion scale.
        whole_day_scale_max: Largest portion scale when the planned meals are all the client
            eats, so one meal may carry a whole day; a portion above ``scale_max`` is flagged.
        scale_step: Portion scales are rounded to multiples of this.
        repair_rounds: Rounds of swapping meals on days outside tolerance before the week is
            infeasible; 0 turns repair off.
        repair_candidates: Next-ranked safe recipes tried for each meal in a repair round.
    """

    retrieval_k: Annotated[int, Field(ge=1, le=500)]
    mmr_lambda: Probability
    scale_min: PositiveFloat
    scale_max: PositiveFloat
    whole_day_scale_max: PositiveFloat
    scale_step: PositiveFloat
    repair_rounds: Annotated[int, Field(ge=0, le=10)]
    repair_candidates: Annotated[int, Field(ge=1, le=100)]

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.scale_min >= self.scale_max:
            raise ValueError("scale_min must be below scale_max")
        if self.whole_day_scale_max < self.scale_max:
            raise ValueError("whole_day_scale_max must be at least scale_max")
        return self

    def largest_scale(self, *, whole_day: bool) -> float:
        """The largest portion allowed; meals that are all the client eats may be larger."""
        return self.whole_day_scale_max if whole_day else self.scale_max


class RerankSettings(Section):
    """Reordering safe candidates for one client, and the cross-encoder behind it.

    A candidate's score is the weighted mean of four signals, each scaled to [0, 1]: dense
    similarity to the slot's query, the cross-encoder's relevance, how well one serving fits
    the meal's energy (and macronutrient) target, and the share of the client's preferences
    the recipe is tagged with. Weights are tuned on the dev split only.

    Attributes:
        enabled: Rerank at all; off keeps the dense order (ablation A3).
        model: The cross-encoder's name as fastembed knows it. Only ``nox -s index`` runs it.
        repository: The Hugging Face repository holding its ONNX files.
        revision: The repository commit to download.
        batch_size: Query and recipe pairs scored per batch while building the index.
        dense_weight: Weight of dense similarity.
        cross_encoder_weight: Weight of the cross-encoder's score.
        nutrient_fit_weight: Weight of the fit to the meal's nutrition targets.
        preference_weight: Weight of the client's preferences.
    """

    enabled: bool
    model: Annotated[str, Field(min_length=1)]
    repository: Annotated[str, Field(min_length=1)]
    revision: Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]
    batch_size: PositiveInt
    dense_weight: NonNegativeFloat
    cross_encoder_weight: NonNegativeFloat
    nutrient_fit_weight: NonNegativeFloat
    preference_weight: NonNegativeFloat

    @model_validator(mode="after")
    def _some_weight(self) -> Self:
        weights = (
            self.dense_weight,
            self.cross_encoder_weight,
            self.nutrient_fit_weight,
            self.preference_weight,
        )
        if not sum(weights) > 0:
            raise ValueError("at least one rerank weight must be above 0")
        return self


class AgentSettings(Section):
    """The revision agent: its turn budget, its memory and how it learns from rejections.

    Attributes:
        max_actions_per_turn: Actions the model may take before a turn must end.
        max_message_chars: Longest request a dietitian may send, in characters.
        history_turns: Earlier turns of the conversation shown to the model.
        feedback_weight: How far each rejected recipe moves its meal's query away from it;
            0 turns relevance feedback off (ablation A7).
        pattern_rejections: Rejected recipes sharing a knowledge-graph ancestor that make the
            agent ask whether to exclude it; 0 turns the question off (ablation A7).
        single_step: One model call per request, with no action's result shown back to the
            model (ablation A6). Off, the model sees each result and may act again.
        energy_step_pct: How much one "lighter" or "bigger" request moves a meal's energy. It
            must exceed what the energy tolerance can absorb, or a portion may not change.
        max_energy_shift_pct: The furthest a meal's energy may move from its share in total.
        max_sessions: Revision sessions kept in memory; the oldest is dropped beyond this.
    """

    max_actions_per_turn: Annotated[int, Field(ge=1, le=20)]
    max_message_chars: Annotated[int, Field(ge=1, le=10_000)]
    history_turns: Annotated[int, Field(ge=0, le=50)]
    feedback_weight: Annotated[float, Field(ge=0.0, le=1.0)]
    pattern_rejections: Annotated[int, Field(ge=0, le=20)]
    single_step: bool
    energy_step_pct: Annotated[float, Field(gt=0.0, le=50.0)]
    max_energy_shift_pct: Annotated[float, Field(gt=0.0, le=90.0)]
    max_sessions: Annotated[int, Field(ge=1, le=10_000)]


class ReviewSettings(Section):
    """Attention routing: which recipes the dietitian is asked to look at first.

    Attributes:
        max_flagged: Recipes flagged for a second look at most.
        edge_fraction: A day whose energy is off by more than this share of the tolerance is
            near the edge, and its meals are flagged.
        alternatives: Safe recipes offered in place of a meal, best ranked first.
    """

    max_flagged: Annotated[int, Field(ge=0, le=50)]
    edge_fraction: Probability
    alternatives: Annotated[int, Field(ge=0, le=10)]


class ShoppingSettings(Section):
    """Rounding the week's ingredient totals up to amounts a shopper can buy.

    Attributes:
        ounce_step: Weights under a pound round up to multiples of this many ounces.
        pound_step: Weights of a pound or more round up to multiples of this many pounds.
        fluid_ounce_step: Liquids round up to multiples of this many fluid ounces.
        teaspoon_step: Spoon measures under a tablespoon round up to this many teaspoons.
        tablespoon_step: Larger spoon measures round up to this many tablespoons.
        spoon_limit_tbsp: Spoon measures above this many tablespoons are bought by the fluid
            ounce instead, so a week's olive oil reads 25 fl oz rather than 49 tbsp.
        not_bought: Knowledge-graph ingredients left off the list, such as tap water.
        pantry: Knowledge-graph ingredients most kitchens keep, such as salt and spices. They
            stay on the list, matched like any item, under "check the pantry" rather than
            "to buy", because one jar lasts many weeks.
    """

    ounce_step: PositiveFloat
    pound_step: PositiveFloat
    fluid_ounce_step: PositiveFloat
    teaspoon_step: PositiveFloat
    tablespoon_step: PositiveFloat
    spoon_limit_tbsp: PositiveFloat
    not_bought: frozenset[Annotated[str, Field(min_length=1)]]
    pantry: frozenset[Annotated[str, Field(min_length=1)]]


class ExplainSettings(Section):
    """The grounded plan explanation: how much context the model sees and how much it writes.

    Attributes:
        max_sentences: Sentences kept at most; the model is asked for no more.
        max_rejections: Recipes the safety check rejected that are given as facts.
        max_ingredients: Ingredients named in each meal's fact, in recipe order.
        max_citations: Facts one sentence may cite; a sentence citing more is dropped.
    """

    max_sentences: Annotated[int, Field(ge=1, le=30)]
    max_rejections: Annotated[int, Field(ge=0, le=50)]
    max_ingredients: Annotated[int, Field(ge=1, le=50)]
    max_citations: Annotated[int, Field(ge=1, le=10)]


class BaselineSettings(Section):
    """The single-prompt baseline, A0 (ADR-046).

    Attributes:
        max_tokens: Output budget of its one call; a week and its list need far more than a
            parse does.
    """

    max_tokens: Annotated[int, Field(ge=256, le=32768)]


class EvalSettings(Section):
    """Evaluation runs (ADR-046). An ablation file overrides these and nothing else it need not.

    Attributes:
        system: ``nutricart`` runs the full pipeline; ``single_prompt`` runs the A0 baseline.
        library: The recipe library planned from; every reported number names it.
        attempts: Runs of each note, for pass^k. Each attempt after the first keys its model
            calls by its number, so it gets a reply of its own rather than the first one's.
        conversations: Whether to run the split's scripted conversations too.
        reviewer_max_actions: Rejections the simulated reviewer makes at most before it gives
            up on a conversation.
        git_timeout_s: How long the manifest waits for git to name the commit.
        coverage_min: Compliant recipes a library needs per planned meal type for a note to
            count as supported (ADR-021, ADR-023); an unsupported note is reported apart and
            left out of task success.
        checker: The safety checker the system plans with: ``knowledge_graph``, or
            ``keyword`` (ablation A2), which matches only the words of each allergen's,
            diet's and exclusion's root foods. Scoring always uses the knowledge graph.
        verifier: Whether the planner sizes portions from the nutrient table, repairs days
            outside tolerance and refuses a week still outside it. Off is ablation A4.
        grid_energy_kcal: Daily energy targets of the profile-grid stress benchmark.
        grid_max_allergens: The grid combines every set of up to this many allergen classes.
        grid_servings: Servings of every grid profile.
    """

    system: SystemName
    library: LibraryName
    attempts: Annotated[int, Field(ge=1, le=20)]
    conversations: bool
    reviewer_max_actions: Annotated[int, Field(ge=0, le=50)]
    git_timeout_s: PositiveFloat
    coverage_min: dict[MealType, Annotated[int, Field(ge=1, le=100)]]
    checker: CheckerName
    verifier: bool
    grid_energy_kcal: tuple[Annotated[int, Field(ge=1000, le=4000)], ...] = Field(min_length=1)
    grid_max_allergens: Annotated[int, Field(ge=0, le=9)]
    grid_servings: Annotated[int, Field(ge=1, le=8)]


class ArchiveSettings(Section):
    """Downloading the archive library's source files for an import (ADR-023).

    Attributes:
        timeout_s: Seconds to wait for each source file.
        max_file_mb: Largest source file accepted; a larger one is refused unread.
    """

    timeout_s: PositiveFloat
    max_file_mb: Annotated[int, Field(ge=1, le=1000)]


class CommerceSettings(Section):
    """Matching the shopping list to a store's products. Nothing is ever purchased.

    Attributes:
        enabled: Whether plans are matched to store products at all.
        provider: Registered store name.
        location_id: The store whose products are searched. Empty searches without a store,
            so products carry no store-specific availability or price.
        location_name: How the demo names that store. It is the operator's text, kept with
            the id, so showing it needs no call to the store.
        search_limit: Products fetched per shopping-list item.
        max_concurrent_searches: Store searches in flight at once, capped at the commerce
            rate per second; the rate limit still paces them.
        alternatives: Runner-up products kept per item, for the dietitian to choose instead.
        min_name_score: Lowest score of a product's name against the item's for the product
            to be a candidate. A form the item does not ask for, such as "powder", costs 0.45
            of the score, which keeps garlic powder out for garlic.
        size_fit_weight: Share of a match's confidence given to how well the package size
            covers the quantity; the rest is how well the product's name matches.
        unknown_size_fit: Size fit given to a product whose size cannot be compared with the
            item's unit, such as a jar of cumin in ounces for a recipe's teaspoons.
    """

    enabled: bool
    provider: Annotated[str, Field(min_length=1)]
    location_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9-]{0,32}$")]
    location_name: Annotated[str, Field(max_length=200)]
    search_limit: Annotated[int, Field(ge=1, le=50)]
    max_concurrent_searches: Annotated[int, Field(ge=1, le=32)]
    alternatives: Annotated[int, Field(ge=0, le=9)]
    min_name_score: Probability
    size_fit_weight: Probability
    unknown_size_fit: Probability


class KrogerSettings(Section):
    """The Kroger public API: product search, and a client's cart after they sign in.

    Attributes:
        base_url: The API root.
        scope: The OAuth scope requested for product search.
        timeout_s: Connect, read, write and pool timeout per request.
        token_refresh_margin_s: A token is renewed this long before it expires.
        cart_scope: The OAuth scope a client grants so their cart can be filled.
        redirect_uri: Where Kroger returns the browser after the client signs in; it must be
            registered with the Kroger application.
        cart_modality: How the client collects the order, as Kroger's cart expects.
    """

    base_url: HttpsUrl
    scope: Annotated[str, Field(min_length=1)]
    timeout_s: PositiveFloat
    token_refresh_margin_s: NonNegativeFloat
    cart_scope: Annotated[str, Field(min_length=1)]
    redirect_uri: Annotated[str, Field(pattern=r"^https?://[^\s]+$", max_length=200)]
    cart_modality: Literal["PICKUP", "DELIVERY"]


@dataclass(frozen=True, slots=True)
class ModeFallback:
    """Why the process runs offline although another mode was the default."""

    requested: Mode
    missing: tuple[SecretName, ...]


class Settings(BaseSettings):
    """The validated configuration of one process. Build it with :func:`load_settings`."""

    model_config = SettingsConfigDict(
        env_prefix=ENV_PREFIX,
        env_nested_delimiter=ENV_NESTED_DELIMITER,
        extra="forbid",
        frozen=True,
        case_sensitive=False,
    )

    mode: Mode
    seed: Annotated[int, Field(ge=0)]
    required_secrets: frozenset[SecretName] = frozenset()
    paths: PathSettings
    cache: CacheSettings
    retry: RetryPolicy
    rate_limits: RateLimits
    faults: FaultPolicy
    tracing: TracingSettings
    logging: LoggingSettings
    api: ApiSettings
    ui: UiSettings
    http: HttpSettings
    llm: LlmSettings
    groq: GroqSettings
    intake: IntakeSettings
    fdc: FdcSettings
    nutrition: NutritionSettings
    embeddings: EmbeddingSettings
    planning: PlanningSettings
    rerank: RerankSettings
    agent: AgentSettings
    review: ReviewSettings
    explain: ExplainSettings
    baseline: BaselineSettings
    eval: EvalSettings
    shopping: ShoppingSettings
    commerce: CommerceSettings
    kroger: KrogerSettings
    archive: ArchiveSettings
    groq_api_key: SecretStr | None = Field(default=None, validation_alias="GROQ_API_KEY")
    fdc_api_key: SecretStr | None = Field(default=None, validation_alias="FDC_API_KEY")
    kroger_client_id: SecretStr | None = Field(default=None, validation_alias="KROGER_CLIENT_ID")
    kroger_client_secret: SecretStr | None = Field(
        default=None, validation_alias="KROGER_CLIENT_SECRET"
    )

    _root: Path = PrivateAttr(default_factory=Path.cwd)
    _fallback: ModeFallback | None = PrivateAttr(default=None)

    @model_validator(mode="after")
    def _mode_rules(self) -> Self:
        if self.mode == "offline" and self.cache.policy != "read_only":
            raise ValueError(
                "offline mode reads only committed fixtures, so cache.policy must be read_only"
            )
        if self.mode != "offline" and self.cache.policy == "read_only":
            raise ValueError(
                f"{self.mode} mode calls live services, so cache.policy cannot be read_only. "
                "Remove NUTRICART_CACHE__POLICY to use the profile's policy"
            )
        missing = sorted(name for name in self.required_secrets if self.secret(name) is None)
        if missing:
            raise ValueError(
                f"{self.mode} mode needs these environment variables: {', '.join(missing)}"
            )
        return self

    @model_validator(mode="after")
    def _records_only_into_a_writable_cache(self) -> Self:
        if self.cache.record_fixtures and self.cache.policy != "read_write":
            raise ValueError("cache.record_fixtures needs cached mode (cache.policy read_write)")
        return self

    @property
    def fallback(self) -> ModeFallback | None:
        """Set when the default mode lacked its keys and the process fell back to offline."""
        return self._fallback

    @property
    def root(self) -> Path:
        """The project root that relative paths resolve against."""
        return self._root

    def resolve(self, path: Path) -> Path:
        """Resolve a configured path against the project root."""
        return path if path.is_absolute() else self._root / path

    def secret(self, name: SecretName) -> SecretStr | None:
        """Return a secret, treating empty and placeholder values as absent."""
        value: SecretStr | None = getattr(self, _SECRET_FIELDS[name])
        if value is None or _is_placeholder(value.get_secret_value()):
            return None
        return value

    def fingerprint(self) -> str:
        """SHA-256 of every resolved setting except the secrets, for run manifests."""
        public = self.model_dump(mode="json", exclude=set(_SECRET_FIELDS.values()))
        encoded = json.dumps(public, sort_keys=True, ensure_ascii=False).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def secret_values(self) -> tuple[str, ...]:
        """Every configured secret value, for the log and trace redactor only."""
        return tuple(
            secret.get_secret_value()
            for name in _SECRET_FIELDS
            if (secret := self.secret(name)) is not None
        )


def env_var_names() -> tuple[str, ...]:
    """Every environment variable the configuration reads, for docs and drift tests."""
    names: list[str] = [ROOT_ENV_VAR]

    def walk(model: type[BaseModel], prefix: str) -> None:
        for field_name, field in model.model_fields.items():
            annotation = field.annotation
            if isinstance(field.validation_alias, str):
                names.append(field.validation_alias)
            elif isinstance(annotation, type) and issubclass(annotation, BaseModel):
                walk(annotation, f"{prefix}{field_name.upper()}{ENV_NESTED_DELIMITER}")
            else:
                names.append(f"{prefix}{field_name.upper()}")

    walk(Settings, ENV_PREFIX)
    return tuple(names)


def load_settings(
    *,
    root: Path | None = None,
    mode: Mode | None = None,
    overrides: Sequence[Path] = (),
    forced: Sequence[Path] = (),
    use_env_file: bool = True,
) -> Settings:
    """Load, merge and validate configuration, failing fast with a safe message.

    Args:
        root: Project root. Defaults to ``$NUTRICART_ROOT``, then the working directory.
        mode: Forces a mode, overriding ``NUTRICART_MODE`` and ``base.yaml``.
        overrides: Extra YAML files merged after the profile, such as an ablation config.
        forced: YAML files merged above the environment, for a choice made explicitly at run
            time, such as the demo's fault toggle.
        use_env_file: Whether to read ``<root>/.env``. Tests turn this off.

    Returns:
        The validated settings.

    Raises:
        ConfigError: A file is missing or malformed, a value is invalid, a secret appears in
            YAML, or a secret the mode requires is absent. The message names fields and
            variables, never values.
    """
    project_root = (root or Path(os.environ.get(ROOT_ENV_VAR) or Path.cwd())).resolve()
    config_dir = project_root / "config"
    base = _read_yaml(config_dir / "base.yaml", project_root)
    env_layer = EnvSettingsSource(Settings)()
    env_file = project_root / ".env"
    dotenv_layer: dict[str, Any] = (
        DotEnvSettingsSource(Settings, env_file=env_file)()
        if use_env_file and env_file.is_file()
        else {}
    )

    explicit = mode or env_layer.get("mode") or dotenv_layer.get("mode")
    selected: Mode | None = explicit or base.get("mode")
    if selected is None or selected not in get_args(Mode):
        raise ConfigError(
            _INVALID,
            errors={"mode": [f"Must be one of: {', '.join(get_args(Mode))}."]},
        )

    def merged_for(chosen: str) -> dict[str, Any]:
        profile = _read_yaml(config_dir / "profiles" / f"{chosen}.yaml", project_root)
        yaml_layers = [base, profile, *(_read_yaml(path, project_root) for path in overrides)]
        forced_layers = [_read_yaml(path, project_root) for path in forced]
        for layer in (*yaml_layers, *forced_layers):
            _reject_secrets(layer)
        return _deep_merge(*yaml_layers, dotenv_layer, env_layer, *forced_layers, {"mode": chosen})

    merged = merged_for(selected)
    fallback: ModeFallback | None = None
    if not explicit and selected != _FALLBACK_MODE and (missing := _missing_secrets(merged)):
        fallback = ModeFallback(requested=selected, missing=missing)
        merged = merged_for(_FALLBACK_MODE)
    try:
        settings = Settings.model_validate(merged)
    except ValidationError as exc:
        # Built from loc and msg only: the original error embeds input values, which can
        # include secrets, so it is deliberately not chained.
        raise ConfigError(_INVALID, errors=validation_messages(exc)) from None
    settings._root = project_root
    settings._fallback = fallback
    return settings


def _is_placeholder(value: str) -> bool:
    return value.strip().lower() in _PLACEHOLDER_SECRETS


def _missing_secrets(merged: Mapping[str, Any]) -> tuple[SecretName, ...]:
    """Secrets the merged layers require but do not provide.

    Only the secrets are inspected, so the decision to fall back never depends on another
    setting. An invalid requirement list returns nothing here; full validation reports it.
    """
    try:
        required = TypeAdapter(frozenset[SecretName]).validate_python(
            merged.get("required_secrets", ())
        )
    except ValidationError:
        return ()

    def provided(name: str) -> bool:
        value = merged.get(name, merged.get(name.lower()))
        return isinstance(value, str) and not _is_placeholder(value)

    return tuple(sorted(name for name in required if not provided(name)))


def _read_yaml(path: Path, root: Path) -> dict[str, Any]:
    shown = path.relative_to(root).as_posix() if path.is_relative_to(root) else path.name
    return read_mapping(path, shown=shown, message=_INVALID)


def _reject_secrets(layer: Mapping[str, Any]) -> None:
    forbidden = {name.lower() for name in _SECRET_FIELDS} | set(_SECRET_FIELDS.values())
    found = sorted(key for key in layer if key.lower() in forbidden)
    if found:
        raise ConfigError(
            _INVALID,
            errors={key: ["Secrets must come from the environment, never YAML."] for key in found},
        )


def _deep_merge(*layers: Mapping[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for layer in layers:
        for key, value in layer.items():
            current = merged.get(key)
            if isinstance(current, dict) and isinstance(value, Mapping):
                merged[key] = _deep_merge(current, value)
            else:
                merged[key] = value
    return merged
