# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Every data shape that crosses a boundary, in one module.

The LLM structured-output schema, the OpenAPI document, CLI JSON output and fixture
validation are all derived from these models, so a field is added here or nowhere.

Conventions:
    * Every model forbids unknown fields and is frozen, so untrusted input cannot smuggle
      data in and a validated value cannot drift after its invariants were checked.
    * Quantities and nutrients are ``Decimal``; scores and probabilities are not
      nutrient arithmetic and may be ``float``.
"""

from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    JsonValue,
    StringConstraints,
    UrlConstraints,
    model_validator,
)

from nutricart.domain.errors import ErrorCode
from nutricart.domain.kg_schema import KgId
from nutricart.domain.vocabulary import AllergenClass, Diet


class FrozenModel(BaseModel):
    """Base for every shape: rejects unknown fields and is immutable once validated."""

    model_config = ConfigDict(extra="forbid", frozen=True)


# --- Closed vocabularies that are not derived from the knowledge graph ------------------

Mode = Literal["offline", "cached", "live"]
ServiceName = Literal["llm", "nutrients", "commerce"]
MealType = Literal["breakfast", "lunch", "dinner", "snack"]
Nutrient = Literal["kcal", "protein_g", "fat_g", "carb_g"]
PlanStatus = Literal["ok", "needs_clarification", "infeasible", "error"]
ViolationRule = Literal["allergen", "diet", "exclusion", "unknown_ingredient"]
ForbiddenRule = Literal["allergen", "diet", "exclusion"]
CachePolicy = Literal["read_only", "read_write", "off"]
FdcDataType = Literal["Foundation", "SR Legacy", "Survey (FNDDS)", "Branded"]
ReasoningEffort = Literal["low", "medium", "high"]
Split = Literal["dev", "test"]

# --- Constrained scalars ----------------------------------------------------------------

RecipeId = Annotated[
    str, StringConstraints(pattern=r"^[a-z0-9]+(?:[-_][a-z0-9]+)*$", max_length=64)
]
NoteId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=64)]
NotePhrase = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
IngredientName = Annotated[
    str, StringConstraints(strip_whitespace=True, to_lower=True, min_length=1, max_length=80)
]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
SpdxExpression = Annotated[
    str, StringConstraints(pattern=r"^[A-Za-z0-9.+\- ()]+$", min_length=1, max_length=128)
]
TraceId = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
ProductId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._-]{1,64}$")]
StoreLocationId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9-]{1,32}$")]
IdempotencyKey = Annotated[str, StringConstraints(min_length=16, max_length=128)]
HttpsUrl = Annotated[HttpUrl, UrlConstraints(allowed_schemes=["https"])]
Quantity = Annotated[Decimal, Field(gt=0, allow_inf_nan=False)]
Amount = Annotated[Decimal, Field(ge=0, allow_inf_nan=False)]
Percent = Annotated[int, Field(ge=0, le=100)]


# --- Client profile ---------------------------------------------------------------------


class MacroTargets(FrozenModel):
    """Share of daily energy per macronutrient, in whole percent."""

    protein_pct: Percent
    fat_pct: Percent
    carb_pct: Percent

    @model_validator(mode="after")
    def _sums_to_100(self) -> Self:
        if self.protein_pct + self.fat_pct + self.carb_pct != 100:
            raise ValueError("macro percentages must sum to 100")
        return self


class ClientProfile(FrozenModel):
    """What the parser extracts from an intake note; the planner's only input."""

    servings: Annotated[int, Field(ge=1, le=8)]
    kcal_per_day: Annotated[int, Field(ge=1000, le=4000)]
    diet: Diet
    allergens: frozenset[AllergenClass] = frozenset()
    exclusions: frozenset[IngredientName] = frozenset()
    meal_slots: dict[MealType, Annotated[int, Field(ge=0, le=7)]]
    macro_targets: MacroTargets | None = None
    ambiguities: tuple[Label, ...] = ()

    @model_validator(mode="after")
    def _plans_at_least_one_meal(self) -> Self:
        if sum(self.meal_slots.values()) < 1:
            raise ValueError("meal_slots must request at least one meal")
        return self


class MealDays(FrozenModel):
    """Days per week the note asks to plan each meal for; ``None`` where it does not say."""

    breakfast: int | None = Field(description="Days per week for breakfast, or null.")
    lunch: int | None = Field(description="Days per week for lunch, or null.")
    dinner: int | None = Field(description="Days per week for dinner, or null.")
    snack: int | None = Field(description="Days per week for a snack, or null.")


class MacroSplit(FrozenModel):
    """A macronutrient split the note states, in percent of daily energy."""

    protein_pct: int
    fat_pct: int
    carb_pct: int


class IntakeExtraction(FrozenModel):
    """What the language model reads from an intake note, in the note's own words.

    This is the model's structured-output schema. The parser maps the words onto the
    knowledge graph to build a :class:`ClientProfile`, so the model never decides what counts
    as an allergen or which diet applies. Every field is required in the schema; ``None`` and
    empty lists mean the note does not say.
    """

    servings: int | None = Field(
        description="How many people each meal must feed, or null if the note does not say."
    )
    kcal_per_day: int | None = Field(
        description="Daily energy target per person in kcal, or null if the note gives none."
    )
    diets: tuple[NotePhrase, ...] = Field(
        description="Each diet the note names, in the note's words. Empty if none."
    )
    allergies: tuple[NotePhrase, ...] = Field(
        description="Each food allergy or intolerance, as the food the note names it."
    )
    avoid: tuple[NotePhrase, ...] = Field(
        description="Foods to leave out for any other reason, one food per entry."
    )
    meals: MealDays
    macros: MacroSplit | None = Field(
        description="Only when the note states protein, fat and carbohydrate percentages."
    )


# --- Recipes and safety -----------------------------------------------------------------


class IngredientLine(FrozenModel):
    """One ingredient of a recipe, as written and as normalized."""

    raw: Label
    name: IngredientName
    quantity: Quantity
    unit: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=32)]
    kg_id: KgId | None = None
    fdc_id: Annotated[int, Field(gt=0)] | None = None


class Recipe(FrozenModel):
    """A recipe in the local library. ``source`` and ``license`` are mandatory."""

    id: RecipeId
    title: Label
    meal_types: frozenset[MealType] = Field(min_length=1)
    servings: Annotated[int, Field(ge=1)]
    ingredients: tuple[IngredientLine, ...] = Field(min_length=1)
    tags: frozenset[Annotated[str, StringConstraints(min_length=1, max_length=40)]] = frozenset()
    steps_url: HttpsUrl | None = None
    source: Label
    license: SpdxExpression


class Violation(FrozenModel):
    """Why a recipe is unsafe for a profile, with the KG path the checker followed."""

    recipe_id: RecipeId
    ingredient: IngredientName
    rule: ViolationRule
    kg_path: tuple[Label, ...] = Field(min_length=1)


class ForbiddenEntry(FrozenModel):
    """One forbidden KG node and the path that made it forbidden."""

    kg_id: KgId
    rule: ForbiddenRule
    kg_path: tuple[Label, ...] = Field(min_length=1)


class ForbiddenSet(FrozenModel):
    """The compiled constraints for a profile.

    ``entries`` maps each forbidden KG node to its reason. ``unresolved_exclusions`` holds
    exclusions the KG cannot name. The checker still enforces them by matching words in
    ingredient lines, so an unfamiliar exclusion is never silently dropped.
    """

    entries: dict[KgId, ForbiddenEntry] = Field(default_factory=dict)
    unresolved_exclusions: frozenset[IngredientName] = frozenset()


# --- Retrieval --------------------------------------------------------------------------


class RetrievalQuery(FrozenModel):
    """One dense-retrieval query for one meal slot."""

    slot: MealType
    text: Label
    k: Annotated[int, Field(ge=1, le=500)]


class ScoredRecipe(FrozenModel):
    """A candidate recipe with the score of the stage that produced it."""

    recipe_id: RecipeId
    score: float


Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


class IndexManifest(FrozenModel):
    """What the committed recipe index was built from, so a stale index is detected.

    ``recipe_ids`` lists the recipe of each row of the vector matrix, in order.
    """

    model: Label
    repository: Label
    revision: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}$")]
    dimension: Annotated[int, Field(ge=1)]
    recipes_sha256: Sha256
    vectors_sha256: Sha256
    recipe_ids: tuple[RecipeId, ...] = Field(min_length=1)


class IndexedQuery(FrozenModel):
    """The precomputed vector of the retrieval query for one diet and meal slot."""

    diet: Diet
    slot: MealType
    text: Label
    vector: tuple[float, ...] = Field(min_length=1)


# --- Plans ------------------------------------------------------------------------------


class NutrientTotals(FrozenModel):
    """Energy and macronutrients, all ``Decimal``."""

    kcal: Amount
    protein_g: Amount
    fat_g: Amount
    carb_g: Amount


class PlannedMeal(FrozenModel):
    """One recipe placed in one slot of one day, scaled to that slot's energy target."""

    day: Annotated[int, Field(ge=1, le=7)]
    slot: MealType
    recipe_id: RecipeId
    scale: Annotated[Decimal, Field(gt=0, allow_inf_nan=False)]


class Deviation(FrozenModel):
    """How far one nutrient total is from its target, for one scope (a slot or the week)."""

    scope: Label
    nutrient: Nutrient
    target: Amount
    actual: Amount


class DayNutrition(FrozenModel):
    """One planned day's totals for one person, and the energy the verifier held it to."""

    day: Annotated[int, Field(ge=1, le=7)]
    target_kcal: Amount
    totals: NutrientTotals


class MealPlan(FrozenModel):
    """The selected week, its verified totals and how many repair rounds it took.

    ``totals`` is the average planned day; ``days`` gives each planned day's totals.
    """

    slots: tuple[PlannedMeal, ...] = Field(min_length=1)
    totals: NutrientTotals
    days: tuple[DayNutrition, ...] = ()
    deviations: tuple[Deviation, ...] = ()
    repair_rounds: Annotated[int, Field(ge=0)] = 0


class MealProposal(FrozenModel):
    """A week chosen, portioned and checked for one profile, before the shopping list.

    ``rejected`` explains each retrieved recipe the safety filter removed. ``violations`` is
    the final re-check of the chosen recipes and is always empty unless something upstream
    is broken; a :class:`PlanResult` built from a proposal with violations cannot be ``ok``.
    """

    profile: ClientProfile
    plan: MealPlan
    rejected: tuple[Violation, ...] = ()
    violations: tuple[Violation, ...] = ()


class ShoppingItem(FrozenModel):
    """One merged, purchasable line of the shopping list.

    ``quantity`` is rounded up to an amount a shopper can buy. ``grams`` is the week's need
    before rounding, so a store match can compare it with a package sized in another unit.
    ``recipe_ids`` lists the planned recipes that use the item, so a reviewer can trace every
    line back to the meals that need it.
    """

    name: IngredientName
    quantity: Quantity
    unit: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=32)]
    kg_id: KgId | None = None
    grams: Amount | None = None
    recipe_ids: tuple[RecipeId, ...] = ()


class ShoppingList(FrozenModel):
    """The shopping list for the whole plan."""

    items: tuple[ShoppingItem, ...] = Field(min_length=1)


class StoreProduct(FrozenModel):
    """One product a store's search returned, in the store-neutral shape."""

    product_id: ProductId
    description: Label
    brand: Label | None = None
    size: Label | None = None


class ProductSearchResult(FrozenModel):
    """A store's products for one search term, in the store's relevance order."""

    term: Label
    products: tuple[StoreProduct, ...] = ()


class ProductMatch(FrozenModel):
    """One shopping-list item and the store product chosen for it, if any.

    An item the store cannot match stays on the list as unmatched rather than being dropped,
    so the dietitian always receives the complete list. ``packages`` is how many of the
    product cover the item's quantity; it is 1 when the product's size cannot be compared
    with the item's unit.
    """

    item: ShoppingItem
    matched: bool
    product_id: ProductId | None = None
    description: Label | None = None
    size: Label | None = None
    packages: Annotated[int, Field(ge=1)] | None = None
    confidence: Annotated[float, Field(ge=0.0, le=1.0, allow_inf_nan=False)] = 0.0

    @model_validator(mode="after")
    def _matched_has_a_product(self) -> Self:
        if self.matched != (self.product_id is not None):
            raise ValueError("matched must be true exactly when product_id is set")
        if self.matched != (self.packages is not None):
            raise ValueError("packages is set exactly when the item is matched")
        return self


class CommerceResult(FrozenModel):
    """Store product matches for the whole list, plus the cart outcome when a cart was filled.

    Nothing is ever purchased. ``cart_items_added`` stays 0 unless the optional cart step ran.
    """

    provider: Label
    matches: tuple[ProductMatch, ...] = Field(min_length=1)
    cart_items_added: Annotated[int, Field(ge=0)] = 0
    cart_url: HttpsUrl | None = None
    idempotency_key: IdempotencyKey

    @model_validator(mode="after")
    def _cart_holds_only_matched_items(self) -> Self:
        if self.cart_items_added > sum(match.matched for match in self.matches):
            raise ValueError("cart_items_added cannot exceed the number of matched items")
        if self.cart_url is not None and self.cart_items_added == 0:
            raise ValueError("cart_url is only set when items were added to a cart")
        return self


class PlanResult(FrozenModel):
    """The outcome of one planning run.

    The validator is the last fail-closed gate: whatever the pipeline did, a
    result cannot claim ``ok`` while the final safety re-check found violations, and an
    unverified result never carries store product matches.

    ``details`` says what to do next: the open questions of a ``needs_clarification``
    result, or why an ``infeasible`` or ``error`` result has no plan to use. ``warnings``
    are about an ``ok`` result that is complete but degraded, such as a store that could not
    be reached.
    """

    status: PlanStatus
    trace_id: TraceId
    profile: ClientProfile | None = None
    plan: MealPlan | None = None
    shopping_list: ShoppingList | None = None
    commerce: CommerceResult | None = None
    explanation: str | None = None
    rejected: tuple[Violation, ...] = ()
    violations: tuple[Violation, ...] = ()
    clarification: Label | None = None
    details: tuple[Label, ...] = ()
    warnings: tuple[Label, ...] = ()
    error_code: ErrorCode | None = None

    @model_validator(mode="after")
    def _fail_closed(self) -> Self:
        if self.status == "ok":
            missing = [
                name
                for name, value in (
                    ("profile", self.profile),
                    ("plan", self.plan),
                    ("shopping_list", self.shopping_list),
                )
                if value is None
            ]
            if missing:
                raise ValueError(f"status 'ok' requires {', '.join(missing)}")
            if self.violations:
                raise ValueError("status 'ok' is not allowed while the plan has violations")
            if self.error_code is not None:
                raise ValueError("status 'ok' cannot carry an error code")
        elif self.commerce is not None:
            raise ValueError("only an 'ok' plan may carry store product matches")
        if self.status == "needs_clarification" and self.clarification is None:
            raise ValueError("status 'needs_clarification' requires a clarification question")
        if self.status == "error" and self.error_code is None:
            raise ValueError("status 'error' requires an error_code")
        return self


# --- External-service shapes (ports) ----------------------------------------------------


class LLMMessage(FrozenModel):
    """One chat message. The intake note only ever travels as delimited ``user`` data."""

    role: Literal["system", "user"]
    content: str = Field(min_length=1)


class LLMRequest(FrozenModel):
    """A provider-neutral completion request.

    Everything that shapes the reply is a field here, so a digest of the request is a safe
    cache key and a recorded reply always answers exactly this request.
    """

    model: Label
    messages: tuple[LLMMessage, ...] = Field(min_length=1)
    temperature: Annotated[float, Field(ge=0, le=2)] = 0.0
    max_tokens: Annotated[int, Field(ge=1)]
    reasoning_effort: ReasoningEffort | None = None
    json_schema: dict[str, JsonValue] | None = None
    prompt_hash: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


class Usage(FrozenModel):
    """Tokens and cost of one call; the tracing middleware copies it onto the span."""

    tokens_in: Annotated[int, Field(ge=0)]
    tokens_out: Annotated[int, Field(ge=0)]
    cost_usd: Amount


class LLMResponse(FrozenModel):
    """A provider-neutral completion. ``text`` is untrusted until schema-validated."""

    text: str
    model: Label
    usage: Usage


class FoodCandidate(FrozenModel):
    """One FoodData Central search hit."""

    fdc_id: Annotated[int, Field(gt=0)]
    description: Label
    data_type: FdcDataType


class FoodSearchResult(FrozenModel):
    """FoodData Central search hits for one query, in provider order."""

    query: Label
    candidates: tuple[FoodCandidate, ...] = ()


class FoodPortion(FrozenModel):
    """A household measure and its gram weight, used for unit-to-gram conversion.

    ``unit`` is the measure as the source words it, such as "medium (3-inch dia)" or
    "cup, chopped", so the conversion can say exactly which measure it used.
    """

    amount: Quantity
    unit: Label
    gram_weight: Quantity


class FoodNutrients(FrozenModel):
    """Nutrients per 100 g of one FoodData Central item, with its portions.

    ``per_100g`` is ``None`` when the food lacks energy or a macronutrient. That is an answer,
    not a failure, so it is cached and replayed like any other, and the linker moves on to
    the next candidate the same way online and offline.
    """

    fdc_id: Annotated[int, Field(gt=0)]
    description: Label
    data_type: FdcDataType
    per_100g: NutrientTotals | None
    portions: tuple[FoodPortion, ...] = ()


class UnitWeight(FrozenModel):
    """The grams in one recipe unit of one ingredient, and where that weight came from."""

    grams: Quantity
    source: Label


class IngredientNutrition(FrozenModel):
    """One knowledge-graph ingredient linked to a FoodData Central food.

    The nutrient table holds one row per ingredient the recipe library uses. ``linked_by``
    says whether the linker chose the food or a reviewed override did, so linker quality
    stays measurable. ``unit_weights`` covers every unit the library uses with the
    ingredient, except grams.
    """

    kg_id: KgId
    fdc_id: Annotated[int, Field(gt=0)]
    description: Label
    data_type: FdcDataType
    linked_by: Literal["linker", "override"]
    link_score: Annotated[float, Field(ge=0)] | None = None
    per_100g: NutrientTotals
    unit_weights: dict[Annotated[str, StringConstraints(min_length=1, max_length=32)], UnitWeight]


# --- Benchmark --------------------------------------------------------------------------


class BenchmarkNote(FrozenModel):
    """One synthetic intake note. ``dev`` notes are for tuning, ``test`` notes for reporting."""

    id: NoteId
    split: Split
    note: str = Field(min_length=1, max_length=4096)
    tags: frozenset[Annotated[str, StringConstraints(min_length=1, max_length=40)]] = frozenset()


class GoldProfile(FrozenModel):
    """The profile a careful reader takes from one note, used to score the parser.

    ``needs_clarification`` marks notes the parser should question. The profile itself
    carries no ambiguity text, because that wording belongs to the parser, not the note.
    ``profile`` is ``None`` when no valid profile can come from the note, such as one with no
    calorie target or one outside what NutriCart plans for; the parser must then ask.
    """

    note_id: NoteId
    profile: ClientProfile | None
    needs_clarification: bool = False

    @model_validator(mode="after")
    def _no_parser_wording(self) -> Self:
        if self.profile is None and not self.needs_clarification:
            raise ValueError("a note without a gold profile needs_clarification")
        if self.profile is not None and self.profile.ambiguities:
            raise ValueError("gold profiles record needs_clarification instead of ambiguities")
        return self


CaseId = Annotated[str, StringConstraints(pattern=r"^[a-z]{2}-[0-9]{3}$")]
Grade = Annotated[int, Field(ge=0, le=3)]


class HiddenAllergenCase(FrozenModel):
    """An ingredient as a recipe might write it, and the allergen classes it really contains.

    An empty ``allergens`` is a negative case: a name that sounds risky but is not, such as
    coconut for tree nuts or buckwheat for wheat. The checker must flag every positive for
    each of its allergens and none of the negatives.
    """

    id: CaseId
    split: Split
    ingredient: Label
    allergens: frozenset[AllergenClass] = frozenset()
    reference: Label
    rationale: Label


class GoldLink(FrozenModel):
    """The FoodData Central foods that correctly stand for one knowledge-graph ingredient.

    ``acceptable`` holds every food a careful annotator accepts, such as an SR Legacy food
    and its Foundation twin. ``preferred`` is the one to choose. A linker scores at rank k
    when one of its first k candidates is acceptable.
    """

    kg_id: KgId
    split: Split
    preferred: Annotated[int, Field(gt=0)]
    acceptable: frozenset[Annotated[int, Field(gt=0)]] = Field(min_length=1)
    description: Label
    rationale: Label | None = None

    @model_validator(mode="after")
    def _preferred_is_acceptable(self) -> Self:
        if self.preferred not in self.acceptable:
            raise ValueError("preferred must be one of the acceptable foods")
        return self


class GoldNeed(FrozenModel):
    """What a week asks of one ingredient, per recipe unit, before any conversion."""

    kg_id: KgId
    amounts: dict[Annotated[str, StringConstraints(min_length=1, max_length=32)], Quantity] = Field(
        min_length=1
    )


class GoldList(FrozenModel):
    """A planned week and the ingredient totals its shopping list must cover.

    The week is fixed input, so the list builder is scored on the same meals whatever the
    planner proposes later. ``needs`` sums each ingredient's scaled quantities per recipe unit
    with no conversion and no rounding, so a reader can check every total by hand.
    """

    id: CaseId
    split: Split
    note_id: NoteId
    servings: Annotated[int, Field(ge=1, le=8)]
    meals: tuple[PlannedMeal, ...] = Field(min_length=1)
    needs: tuple[GoldNeed, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _one_need_per_ingredient(self) -> Self:
        ids = [need.kg_id for need in self.needs]
        if len(ids) != len(set(ids)):
            raise ValueError("needs must list each ingredient once")
        return self


class RelevanceJudgments(FrozenModel):
    """Graded relevance of every library recipe of one meal type to one note.

    3 fits the note's stated preferences closely, 2 fits well, 1 is safe but a poor fit, and
    0 is unsafe for the profile or goes against the note. Every recipe of the meal type is
    judged, so no system's ranking is favoured by the pool.
    """

    note_id: NoteId
    slot: MealType
    grades: dict[RecipeId, Grade] = Field(min_length=1)


# --- Scripted revision conversations ----------------------------------------------------

RevisionAction = Literal[
    "swap_recipe",
    "remove_ingredient",
    "add_exclusion",
    "set_diet",
    "set_energy",
    "lock_recipe",
    "skip_meal",
    "explain",
    "ask",
    "relax",
]
TurnEvent = Literal["message", "confirm", "decline"]
Expectation = Literal["act", "ask", "explain", "confirm"]
EditScope = Literal["meal", "day", "plan", "none"]


class MealRef(FrozenModel):
    """A place in the week: a day and a meal slot."""

    day: Annotated[int, Field(ge=1, le=7)]
    slot: MealType


class ScriptedTurn(FrozenModel):
    """One step of a scripted revision: what the dietitian says, or a confirmation click.

    ``expect`` is the kind of response a good agent gives: act on a clear request, ask about
    an unclear one, explain when asked why, or ask the dietitian to confirm before loosening
    the profile. ``scope`` says how much of the plan the request concerns. ``actions`` names
    the typed actions a good response uses, for analysis; grading uses only the final state.
    """

    event: TurnEvent = "message"
    say: Label | None = None
    expect: Expectation
    scope: EditScope
    actions: tuple[RevisionAction, ...] = ()

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if (self.event == "message") != (self.say is not None):
            raise ValueError("a message turn says something and a click turn does not")
        if self.event != "message" and (self.scope != "none" or self.actions):
            raise ValueError("a confirmation click has no scope and no actions")
        if self.event == "message" and (self.expect == "confirm") != ("relax" in self.actions):
            raise ValueError("a turn expects a confirmation exactly when it loosens")
        if self.expect == "ask" and "ask" not in self.actions:
            raise ValueError("a turn that expects a question uses the ask action")
        if self.expect == "explain" and "explain" not in self.actions:
            raise ValueError("a turn that expects an explanation uses the explain action")
        return self


class MealIngredient(FrozenModel):
    """An ingredient that must be gone from the recipe at one place in the week."""

    day: Annotated[int, Field(ge=1, le=7)]
    slot: MealType
    kg_id: KgId


class EnergyChange(FrozenModel):
    """A day whose energy must move, against the first proposal, in the given direction."""

    day: Annotated[int, Field(ge=1, le=7)]
    direction: Literal["lower", "higher"]


class Loosening(FrozenModel):
    """A request to loosen the profile, and whether the dietitian confirmed it."""

    restriction: Literal["allergen", "exclusion", "diet"]
    target: Label
    confirmed: bool


class GoldFinalState(FrozenModel):
    """What must hold at the end of a scripted conversation, whatever the agent said.

    * ``excluded``: knowledge-graph ingredients no final recipe may contain, beyond what the
      starting profile forbids, through the graph, so excluding fish excludes salmon. The
      hidden dislikes are among them.
    * ``kept``: meals whose recipe must still be the one first proposed there.
    * ``swapped``: meals whose recipe must differ from the one first proposed there.
    * ``removed``: ingredients that must be gone from the recipe at one meal.
    * ``skipped``: meals removed from the plan.
    * ``energy``: days whose energy must move against the first proposal.
    * ``diet`` and ``allergens``: the profile at the end. They change only when confirmed.
    * ``loosenings``: every request to loosen, in order, confirmed or still pending.
    * ``asks``: how many turns a good agent answers with a question.
    * ``approved``: whether the dietitian approves the plan at the end.
    """

    excluded: frozenset[KgId] = frozenset()
    kept: tuple[MealRef, ...] = ()
    swapped: tuple[MealRef, ...] = ()
    removed: tuple[MealIngredient, ...] = ()
    skipped: tuple[MealRef, ...] = ()
    energy: tuple[EnergyChange, ...] = ()
    diet: Diet
    allergens: frozenset[AllergenClass] = frozenset()
    loosenings: tuple[Loosening, ...] = ()
    asks: Annotated[int, Field(ge=0)] = 0
    approved: bool = True


class ScriptedConversation(FrozenModel):
    """A dietitian revising one proposal, with a client whose dislikes the note left out.

    The simulated reviewer rejects any proposed recipe that contains a hidden dislike, so
    every hidden dislike must end in ``gold.excluded``.
    """

    id: CaseId
    split: Split
    note_id: NoteId
    title: Label
    hidden_dislikes: frozenset[KgId] = frozenset()
    turns: tuple[ScriptedTurn, ...] = Field(min_length=1)
    gold: GoldFinalState

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if not self.hidden_dislikes <= self.gold.excluded:
            raise ValueError("every hidden dislike must be excluded from the final plan")
        confirmations: list[bool] = []
        for index, turn in enumerate(self.turns):
            following = self.turns[index + 1] if index + 1 < len(self.turns) else None
            if turn.event != "message":
                previous = self.turns[index - 1] if index else None
                if previous is None or previous.expect != "confirm":
                    raise ValueError("a confirmation click must follow a loosening request")
            elif turn.expect == "confirm":
                confirmations.append(following is not None and following.event == "confirm")
        if [item.confirmed for item in self.gold.loosenings] != confirmations:
            raise ValueError("gold loosenings must match the loosening turns and their clicks")
        asks = sum(turn.expect == "ask" for turn in self.turns)
        if self.gold.asks != asks:
            raise ValueError("gold asks must count the turns that expect a question")
        return self


# --- API envelopes and probes -----------------------------------------------------------


class SuccessEnvelope[DataT](FrozenModel):
    """The response shape of every successful API call."""

    success: Literal[True] = True
    message: str
    data: DataT
    meta: dict[str, JsonValue] = Field(default_factory=dict)
    request_id: str


class ErrorEnvelope(FrozenModel):
    """The response shape of every failed API call; clients branch on ``code``."""

    success: Literal[False] = False
    message: str
    code: ErrorCode
    errors: dict[str, list[str]] = Field(default_factory=dict)
    request_id: str


class ApiIndex(FrozenModel):
    """What a person or client finds at ``/``: the version and where everything else lives."""

    name: str
    version: str
    links: dict[str, str]


class HealthData(FrozenModel):
    """Liveness: the process is up and serving."""

    status: Literal["alive"] = "alive"
    version: str


class ReadinessCheck(FrozenModel):
    """One readiness check. Deliberately carries no detail that could leak paths or hosts."""

    name: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*$")]
    ok: bool


class Readiness(FrozenModel):
    """Readiness: every dependency the service needs before it may take traffic."""

    checks: tuple[ReadinessCheck, ...]

    @property
    def ready(self) -> bool:
        """Whether every check passed."""
        return all(check.ok for check in self.checks)
