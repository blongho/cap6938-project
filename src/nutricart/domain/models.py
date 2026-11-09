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
from typing import Annotated, Final, Literal, Self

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
from nutricart.domain.vocabulary import AllergenClass, Diet, RecipeTag


class FrozenModel(BaseModel):
    """Base for every shape: rejects unknown fields and is immutable once validated."""

    model_config = ConfigDict(extra="forbid", frozen=True)


# --- Closed vocabularies that are not derived from the knowledge graph ------------------

Mode = Literal["offline", "cached", "live"]
ServiceName = Literal["llm", "nutrients", "commerce"]
FaultKind = Literal["timeout", "rate_limit", "server_error", "malformed"]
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
# Money in a currency's major unit with cents, such as 3.49 dollars; never a float.
Price = Annotated[Decimal, Field(ge=0, max_digits=9, decimal_places=2, allow_inf_nan=False)]
CurrencyCode = Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]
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
    """What the parser extracts from an intake note; the planner's only input.

    ``preferences`` are recipe tags the client likes. They rank recipes and never filter
    them, so a preference can make a plan more pleasing but never less safe.

    ``meals_cover_day`` is true when the planned meals are all the client eats, as in "eats
    once a day: dinner", so they share the whole day's energy. When it is false, a meal the
    note does not plan is eaten elsewhere, such as a lunch provided at school, and keeps its
    share of the day.
    """

    servings: Annotated[int, Field(ge=1, le=8)]
    kcal_per_day: Annotated[int, Field(ge=1000, le=4000)]
    diet: Diet
    allergens: frozenset[AllergenClass] = frozenset()
    exclusions: frozenset[IngredientName] = frozenset()
    meal_slots: dict[MealType, Annotated[int, Field(ge=0, le=7)]]
    macro_targets: MacroTargets | None = None
    preferences: frozenset[RecipeTag] = frozenset()
    ambiguities: tuple[Label, ...] = ()
    meals_cover_day: bool = False

    @model_validator(mode="after")
    def _plans_at_least_one_meal(self) -> Self:
        if sum(self.meal_slots.values()) < 1:
            raise ValueError("meal_slots must request at least one meal")
        return self


class ClarifyingAnswer(FrozenModel):
    """A question NutriCart asked about a note, and the dietitian's answer to it.

    Answers are added after the note, never edited into it, so the note stays as written.
    """

    question: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)
    ]
    answer: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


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
    likes: tuple[NotePhrase, ...] = Field(
        description=(
            "Cuisines, kinds of dish or ways of cooking the client likes or asks for, in the "
            "note's words, one per entry. Empty if none."
        )
    )
    meals: MealDays
    meals_per_day: int | None = Field(
        description=(
            "How many meals a day the client eats in all, only when the note says so, such as "
            "'eats once a day' (1) or 'only two meals a day' (2). Null otherwise."
        )
    )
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


class RecipeProvenance(FrozenModel):
    """Where an imported recipe came from, and which import rules shaped it.

    ``meal_rule`` names the title rule that assigned the meal type. ``servings_estimated`` is
    true when the source stated no yield and the importer estimated one from energy.
    ``amounts_from_method`` counts ingredient lines whose amount was read from the method.
    """

    collection: Label
    book: Label
    author: Label | None = None
    year: Annotated[int, Field(ge=1500, le=2100)]
    book_url: HttpsUrl
    meal_rule: Label
    servings_estimated: bool
    amounts_from_method: Annotated[int, Field(ge=0)] = 0


class Recipe(FrozenModel):
    """A recipe in the local library. ``source`` and ``license`` are mandatory.

    ``provenance`` is set only on recipes imported from another collection.
    """

    id: RecipeId
    title: Label
    meal_types: frozenset[MealType] = Field(min_length=1)
    servings: Annotated[int, Field(ge=1)]
    ingredients: tuple[IngredientLine, ...] = Field(min_length=1)
    tags: frozenset[Annotated[str, StringConstraints(min_length=1, max_length=40)]] = frozenset()
    steps_url: HttpsUrl | None = None
    source: Label
    license: SpdxExpression
    provenance: RecipeProvenance | None = None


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
    """One dense-retrieval query for one meal slot.

    ``text`` is the slot's diet query. ``preference_texts`` are the client's preference
    queries for the slot, which pull the query towards them. ``rejected`` holds recipes the
    dietitian turned down, which push it away (relevance feedback) and are never returned.
    """

    slot: MealType
    text: Label
    k: Annotated[int, Field(ge=1, le=500)]
    preference_texts: tuple[Label, ...] = ()
    rejected: frozenset[RecipeId] = frozenset()


class ScoredRecipe(FrozenModel):
    """A candidate recipe with the score of the stage that produced it."""

    recipe_id: RecipeId
    score: float


class RankedRecipe(FrozenModel):
    """A reranked candidate, with each signal behind its score, so a rank can be explained.

    Every signal is in [0, 1]. ``matched`` holds the client's preferences the recipe is tagged
    with.
    """

    recipe_id: RecipeId
    score: float
    dense: float
    cross_encoder: float
    nutrient_fit: float
    preference: float
    matched: frozenset[RecipeTag] = frozenset()


Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


class CrossEncoderManifest(FrozenModel):
    """The cross-encoder that scored every query against every recipe, and those scores."""

    model: Label
    repository: Label
    revision: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}$")]
    relevance_sha256: Sha256


class IndexManifest(FrozenModel):
    """What the committed recipe index was built from, so a stale index is detected.

    ``recipe_ids`` lists the recipe of each row of the vector matrix, in order.
    ``cross_encoder`` is set when the index also holds cross-encoder relevance scores.
    """

    model: Label
    repository: Label
    revision: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}$")]
    dimension: Annotated[int, Field(ge=1)]
    recipes_sha256: Sha256
    vectors_sha256: Sha256
    recipe_ids: tuple[RecipeId, ...] = Field(min_length=1)
    cross_encoder: CrossEncoderManifest | None = None


class IndexedQuery(FrozenModel):
    """The precomputed vector of one planning query.

    A query is about one meal slot and either one diet, as in "Dinner recipe suited to the
    vegan diet", or one preference tag, as in "Mexican dinner recipe".
    """

    slot: MealType
    diet: Diet | None = None
    tag: RecipeTag | None = None
    text: Label
    vector: tuple[float, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _one_subject(self) -> Self:
        if (self.diet is None) == (self.tag is None):
            raise ValueError("a query is about exactly one diet or one preference tag")
        return self


# --- Plans ------------------------------------------------------------------------------


class NutrientTotals(FrozenModel):
    """Energy and macronutrients, all ``Decimal``."""

    kcal: Amount
    protein_g: Amount
    fat_g: Amount
    carb_g: Amount


class MealRef(FrozenModel):
    """A place in the week: a day and a meal slot."""

    day: Annotated[int, Field(ge=1, le=7)]
    slot: MealType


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
    ``repair_needed`` says the portioned week was outside its targets before repair, so a
    week can be counted as repaired or not even when no swap was found.
    """

    slots: tuple[PlannedMeal, ...] = Field(min_length=1)
    totals: NutrientTotals
    days: tuple[DayNutrition, ...] = ()
    deviations: tuple[Deviation, ...] = ()
    repair_rounds: Annotated[int, Field(ge=0)] = 0
    repair_needed: bool = False


class EnergyShift(FrozenModel):
    """A meal made lighter or bigger: its share of the day's energy times ``factor``."""

    day: Annotated[int, Field(ge=1, le=7)]
    slot: MealType
    factor: Annotated[Decimal, Field(gt=0, le=2, allow_inf_nan=False)]


class MealWish(FrozenModel):
    """What the dietitian asked a re-planned meal to be: tagged with, or containing, these."""

    day: Annotated[int, Field(ge=1, le=7)]
    slot: MealType
    tags: frozenset[RecipeTag] = frozenset()
    ingredients: frozenset[KgId] = frozenset()


class PlanEdits(FrozenModel):
    """What revisions have settled about a week, beyond the profile; the planner fills the rest.

    * ``fixed``: meals that keep their recipe. Their scales are set again.
    * ``locked``: fixed meals that repair may not swap either.
    * ``skipped``: meals taken out of the week.
    * ``rejected``: recipes never to propose again in the session.
    * ``shifts``: meals whose energy share moved.
    * ``wishes``: what a re-planned meal should be, when the dietitian said.
    * ``variants``: recipes changed by a substitution, which fixed meals may use.

    Edits never make a recipe safe: every meal, fixed or new, is checked again.
    """

    fixed: tuple[PlannedMeal, ...] = ()
    locked: frozenset[MealRef] = frozenset()
    skipped: frozenset[MealRef] = frozenset()
    rejected: frozenset[RecipeId] = frozenset()
    shifts: tuple[EnergyShift, ...] = ()
    wishes: tuple[MealWish, ...] = ()
    variants: tuple[Recipe, ...] = ()

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        fixed = {MealRef(day=meal.day, slot=meal.slot) for meal in self.fixed}
        if len(fixed) != len(self.fixed):
            raise ValueError("a meal is fixed at most once")
        if not self.locked <= fixed:
            raise ValueError("only a fixed meal can be locked")
        if fixed & self.skipped:
            raise ValueError("a skipped meal cannot also be fixed")
        return self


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

    ``quantity`` is what the week's recipes need, rounded up to an amount a shopper can
    measure; what to buy is the store match's packages. ``grams`` is the week's need before
    rounding, so a store match can compare it with a package sized in another unit.
    ``recipe_ids`` lists the planned recipes that use the item, so a reviewer can trace every
    line back to the meals that need it. ``pantry`` marks a staple most kitchens keep, to
    check before buying.
    """

    name: IngredientName
    quantity: Quantity
    unit: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=32)]
    kg_id: KgId | None = None
    grams: Amount | None = None
    recipe_ids: tuple[RecipeId, ...] = ()
    pantry: bool = False


class ShoppingList(FrozenModel):
    """The shopping list for the whole plan."""

    items: tuple[ShoppingItem, ...] = Field(min_length=1)


class StoreProduct(FrozenModel):
    """One product a store's search returned, in the store-neutral shape.

    ``price`` is one package's price at the searched store today, the promotional one when it
    is lower, or ``None`` when the store gives none, as without a store location.
    """

    product_id: ProductId
    description: Label
    brand: Label | None = None
    size: Label | None = None
    price: Price | None = None


class ProductSearchResult(FrozenModel):
    """A store's products for one search term, in the store's relevance order."""

    term: Label
    products: tuple[StoreProduct, ...] = ()


class ProductOption(FrozenModel):
    """A runner-up store product for a list item, offered instead of the chosen one."""

    product_id: ProductId
    description: Label
    size: Label | None = None
    packages: Annotated[int, Field(ge=1)]
    price: Price | None = None
    confidence: Annotated[float, Field(ge=0.0, le=1.0, allow_inf_nan=False)]


class ProductMatch(FrozenModel):
    """One shopping-list item and the store product chosen for it, if any.

    An item the store cannot match stays on the list as unmatched rather than being dropped,
    so the dietitian always receives the complete list. ``packages`` is how many of the
    product cover the item's quantity; it is 1 when the product's size cannot be compared
    with the item's unit. ``price`` is one package's price, when the store gave one.
    ``alternatives`` are the next-best candidates of the same search, best first, for the
    dietitian to choose instead.
    """

    item: ShoppingItem
    matched: bool
    product_id: ProductId | None = None
    description: Label | None = None
    size: Label | None = None
    packages: Annotated[int, Field(ge=1)] | None = None
    confidence: Annotated[float, Field(ge=0.0, le=1.0, allow_inf_nan=False)] = 0.0
    price: Price | None = None
    alternatives: tuple[ProductOption, ...] = ()

    @model_validator(mode="after")
    def _matched_has_a_product(self) -> Self:
        if self.matched != (self.product_id is not None):
            raise ValueError("matched must be true exactly when product_id is set")
        if self.matched != (self.packages is not None):
            raise ValueError("packages is set exactly when the item is matched")
        if (self.price is not None or self.alternatives) and not self.matched:
            raise ValueError("only a matched item has a price or alternatives")
        return self


class CartLine(FrozenModel):
    """One store product and how many packages of it go into the client's cart."""

    product_id: ProductId
    quantity: Annotated[int, Field(ge=1, le=99)]


class CartReceipt(FrozenModel):
    """What one hand-off of an approved list to a store cart did.

    Only items to buy are sent: matched, not already owned. Nothing is purchased; the client
    reviews the cart and checks out in the store's own app. ``simulated`` is true when no
    store was contacted, as in offline mode.
    """

    provider: Label
    version: Annotated[int, Field(ge=1)]
    lines: tuple[CartLine, ...] = Field(min_length=1)
    unmatched: Annotated[int, Field(ge=0)] = 0
    simulated: bool
    cart_url: HttpsUrl | None = None


class CommerceResult(FrozenModel):
    """Store product matches for the whole list, plus the cart outcome when a cart was filled.

    Nothing is ever purchased. ``cart_items_added`` stays 0 unless the optional cart step ran.

    The cost is an estimate from the store's prices today: ``estimated_cost`` covers the items
    to buy, ``pantry_cost`` what the pantry staples would cost if none were at home, and
    ``unpriced`` counts the items to buy that have no price, unmatched ones included. A total
    is ``None`` when none of its items has a price.
    """

    provider: Label
    matches: tuple[ProductMatch, ...] = Field(min_length=1)
    currency: CurrencyCode = "USD"
    estimated_cost: Price | None = None
    pantry_cost: Price | None = None
    unpriced: Annotated[int, Field(ge=0)] = 0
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


ContextId = Annotated[str, StringConstraints(pattern=r"^[A-Z][0-9]{1,3}$")]
ContextKind = Literal["profile", "meal", "nutrition", "safety", "rejection"]
DropReason = Literal[
    "no_citation", "unknown_citation", "too_many_citations", "unsupported_number", "over_limit"
]
_EXPLANATION_TEXT_MAX: Final = 600


class ContextItem(FrozenModel):
    """One fact an explanation may cite. Code builds it from the checked plan, never a model."""

    id: ContextId
    kind: ContextKind
    text: Annotated[str, StringConstraints(min_length=1, max_length=2000)]


class ExplanationSentence(FrozenModel):
    """A sentence that passed the grounding check, with the facts it cites."""

    text: Annotated[str, StringConstraints(min_length=1, max_length=_EXPLANATION_TEXT_MAX)]
    cites: tuple[ContextId, ...] = Field(min_length=1)


class DroppedSentence(FrozenModel):
    """A sentence the grounding check removed, and why, so groundedness can be measured."""

    text: Annotated[str, StringConstraints(max_length=_EXPLANATION_TEXT_MAX)]
    reason: DropReason


class Explanation(FrozenModel):
    """Why the plan fits the client, in sentences that each cite the plan's own facts.

    ``context`` holds every fact the model was given, so a reader can check each citation.
    """

    sentences: tuple[ExplanationSentence, ...]
    context: tuple[ContextItem, ...] = Field(min_length=1)
    dropped: tuple[DroppedSentence, ...] = ()


class GroundednessLabel(FrozenModel):
    """A labeller's reading of one kept explanation sentence, claim by claim.

    ``claims`` counts the separate statements the sentence makes; ``supported`` counts those
    its cited facts establish on their own, comparisons and generalisations included. A
    sentence that states nothing checkable has no claims, and adds nothing to the score.
    """

    note_id: NoteId
    sentence: Annotated[int, Field(ge=1)]
    claims: Annotated[int, Field(ge=0)]
    supported: Annotated[int, Field(ge=0)]

    @model_validator(mode="after")
    def _supported_within_claims(self) -> Self:
        if self.supported > self.claims:
            raise ValueError("supported cannot exceed claims")
        return self


class DraftSentence(FrozenModel):
    """One sentence of the model's explanation, before the grounding check."""

    text: str = Field(description="One plain sentence, without fact ids in it.")
    cites: list[str] = Field(description="The ids of the facts the sentence relies on, such as M2.")


class ExplanationDraft(FrozenModel):
    """The model's structured-output schema for a plan explanation."""

    sentences: list[DraftSentence] = Field(description="The explanation, one sentence per item.")


class PlanResult(FrozenModel):
    """The outcome of one planning run.

    The validator is the last fail-closed gate: whatever the pipeline did, a
    result cannot claim ``ok`` while the final safety re-check found violations, and an
    unverified result never carries store product matches.

    ``details`` says what to do next: the open questions of a ``needs_clarification``
    result, or why an ``infeasible`` or ``error`` result has no plan to use. ``warnings``
    are about an ``ok`` result that is complete but degraded, such as a store that could not
    be reached. ``explanation`` is written only on request, and only for an ``ok`` result.
    """

    status: PlanStatus
    trace_id: TraceId
    profile: ClientProfile | None = None
    plan: MealPlan | None = None
    shopping_list: ShoppingList | None = None
    commerce: CommerceResult | None = None
    explanation: Explanation | None = None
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
        elif self.explanation is not None:
            raise ValueError("only an 'ok' plan may carry an explanation")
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


# --- Revision sessions ------------------------------------------------------------------
#
# A revision changes a proposed week through typed actions (ADR-024, ADR-031). The model picks
# actions through ``AgentDecision``, a flat schema that strict decoding handles reliably; code
# turns each decision into one of the typed actions below and validates it before it runs.

DayNumber = Annotated[int, Field(ge=1, le=7)]
EnergyDirection = Literal["lower", "higher", "balance"]
Restriction = Literal["allergen", "exclusion", "diet"]
SessionId = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
Message = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]


class SwapRecipe(FrozenModel):
    """Re-plan one meal with a recipe not rejected so far, matching ``request`` when it can.

    ``recipe_id`` names the recipe when the dietitian picked one from the meal's alternatives;
    it is checked again like any other meal.
    """

    kind: Literal["swap_recipe"] = "swap_recipe"
    day: DayNumber
    slot: MealType
    request: Label | None = None
    recipe_id: RecipeId | None = None


class RemoveIngredient(FrozenModel):
    """Take one ingredient out of one meal's recipe, using a safe sibling when there is one."""

    kind: Literal["remove_ingredient"] = "remove_ingredient"
    day: DayNumber
    slot: MealType
    ingredient: IngredientName


class AddExclusion(FrozenModel):
    """Exclude a food, and everything under it in the graph, from the whole plan."""

    kind: Literal["add_exclusion"] = "add_exclusion"
    food: IngredientName


class SetDiet(FrozenModel):
    """Move to a stricter diet; a looser one goes through :class:`Relax`."""

    kind: Literal["set_diet"] = "set_diet"
    diet: Diet


class SetEnergy(FrozenModel):
    """Make a day, a slot or one meal lighter or bigger, or spread the difference over the week.

    ``balance`` takes no day or slot: it moves the energy the week lost or gained onto the
    meals that were not shifted, so the week averages the daily target again.
    """

    kind: Literal["set_energy"] = "set_energy"
    day: DayNumber | None = None
    slot: MealType | None = None
    direction: EnergyDirection

    @model_validator(mode="after")
    def _scope(self) -> Self:
        if (self.direction == "balance") != (self.day is None and self.slot is None):
            raise ValueError("balance takes no day or slot, and lower or higher needs one")
        return self


class LockRecipe(FrozenModel):
    """Keep one meal's recipe through later re-plans."""

    kind: Literal["lock_recipe"] = "lock_recipe"
    day: DayNumber
    slot: MealType


class SkipMeal(FrozenModel):
    """Take a meal out of the week, or every meal of a day when ``slot`` is ``None``."""

    kind: Literal["skip_meal"] = "skip_meal"
    day: DayNumber
    slot: MealType | None = None


class Explain(FrozenModel):
    """Gather plan facts about one meal, or the whole plan, optionally about one food."""

    kind: Literal["explain"] = "explain"
    day: DayNumber | None = None
    slot: MealType | None = None
    food: IngredientName | None = None

    @model_validator(mode="after")
    def _meal(self) -> Self:
        if (self.day is None) != (self.slot is None):
            raise ValueError("a meal is named by both its day and its slot")
        return self


class Ask(FrozenModel):
    """Ask the dietitian a question, which ends the turn."""

    kind: Literal["ask"] = "ask"
    question: Label


class Relax(FrozenModel):
    """Ask to loosen the profile. Nothing changes until the dietitian confirms in the UI."""

    kind: Literal["relax"] = "relax"
    restriction: Restriction
    target: Label
    diet: Diet | None = None

    @model_validator(mode="after")
    def _diet_only_for_diets(self) -> Self:
        if self.diet is not None and self.restriction != "diet":
            raise ValueError("only a diet loosening names the diet to move to")
        return self


PlanAction = Annotated[
    SwapRecipe
    | RemoveIngredient
    | AddExclusion
    | SetDiet
    | SetEnergy
    | LockRecipe
    | SkipMeal
    | Explain
    | Ask
    | Relax,
    Field(discriminator="kind"),
]
AgentStep = Literal[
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
    "reply",
]


class AgentDecision(FrozenModel):
    """The model's next step in a revision turn: one action, or the reply that ends the turn.

    This is the model's structured-output schema. Every field is required; ``null`` means the
    step does not use it. Code checks that each action has the fields it needs.
    """

    action: AgentStep = Field(description="The next action, or reply to end the turn.")
    day: int | None = Field(description="Day 1 (Monday) to 7 (Sunday), or null.")
    slot: MealType | None = Field(description="The meal: breakfast, lunch, dinner or snack.")
    food: str | None = Field(
        description=(
            "The food or ingredient in the dietitian's words, for remove_ingredient, "
            "add_exclusion, explain and relax. Otherwise null."
        )
    )
    diet: Diet | None = Field(
        description="The diet for set_diet, or the looser diet for relax of a diet."
    )
    direction: EnergyDirection | None = Field(description="For set_energy only.")
    restriction: Restriction | None = Field(
        description="For relax only: an allergen, an exclusion or the diet."
    )
    text: str | None = Field(
        description=(
            "For ask: the question. For swap_recipe: what the new recipe should be, when the "
            "dietitian said. For reply: the message to the dietitian. Otherwise null."
        )
    )


ToolStatus = Literal["applied", "unchanged", "refused", "pending", "asked", "explained"]
Fact = Annotated[str, StringConstraints(min_length=1, max_length=400)]


class ToolOutcome(FrozenModel):
    """What one action did, as the model and the dietitian are told.

    ``facts`` are plan facts, each with an id in brackets such as ``[R3]``, that a reply may
    cite. ``version`` is the plan version the action produced, when it produced one.
    """

    action: PlanAction
    status: ToolStatus
    message: Annotated[str, StringConstraints(min_length=1, max_length=1000)]
    facts: tuple[Fact, ...] = ()
    version: Annotated[int, Field(ge=1)] | None = None


class MealChange(FrozenModel):
    """One meal whose recipe changed between versions; ``None`` where there was no meal."""

    day: DayNumber
    slot: MealType
    before: RecipeId | None = None
    after: RecipeId | None = None
    before_scale: Decimal | None = None
    after_scale: Decimal | None = None


class PlanDiff(FrozenModel):
    """How one version differs from the one before: meals, list items and nutrition."""

    meals: tuple[MealChange, ...] = ()
    details: tuple[str, ...] = ()
    items_added: tuple[IngredientName, ...] = ()
    items_removed: tuple[IngredientName, ...] = ()
    before: NutrientTotals | None = None
    after: NutrientTotals | None = None


class PlanVersion(FrozenModel):
    """One version of the plan in a revision session, and what made it."""

    number: Annotated[int, Field(ge=1)]
    cause: Label
    result: PlanResult
    diff: PlanDiff | None = None
    edits: PlanEdits = Field(default_factory=PlanEdits)
    owned: dict[str, Decimal] = Field(default_factory=dict)
    verified_products: frozenset[str] = frozenset()
    store_id: str | None = None


class PendingConfirmation(FrozenModel):
    """A loosening the agent asked for, waiting for the dietitian's click."""

    id: Annotated[str, StringConstraints(pattern=r"^p[0-9]+$")]
    restriction: Restriction
    target: Label
    diet: Diet | None = None
    summary: Label


FlagReason = Literal["substitution", "large_portion", "near_tolerance", "low_preference"]


class ReviewFlag(FrozenModel):
    """A meal worth a second look, and why; ``reviewed`` once the dietitian has opened it."""

    day: DayNumber
    slot: MealType
    recipe_id: RecipeId
    reasons: tuple[FlagReason, ...] = Field(min_length=1)
    reviewed: bool = False


class PatternQuestion(FrozenModel):
    """Rejections that share a knowledge-graph ancestor, and the question they raise."""

    food: IngredientName
    question: Label
    recipes: tuple[RecipeId, ...] = Field(min_length=1)


class ConversationTurn(FrozenModel):
    """One request in a session and the agent's answer."""

    message: Message
    reply: Annotated[str, StringConstraints(min_length=1, max_length=4000)]
    outcomes: tuple[ToolOutcome, ...] = ()


class SessionView(FrozenModel):
    """Everything the dietitian sees of a revision session, as of now.

    ``variants`` holds every recipe a substitution made in the session, so any version's
    meals can be named. ``note`` is the intake note the session started from, if any.
    """

    id: SessionId
    note: Annotated[str, Field(max_length=4096)] | None = None
    versions: tuple[PlanVersion, ...] = Field(min_length=1)
    pending: tuple[PendingConfirmation, ...] = ()
    flags: tuple[ReviewFlag, ...] = ()
    locked: frozenset[MealRef] = frozenset()
    variants: tuple[Recipe, ...] = ()
    conversation: tuple[ConversationTurn, ...] = ()
    pattern: PatternQuestion | None = None
    approved: bool = False
    approval_blockers: tuple[str, ...] = ()
    owned: dict[str, Decimal] = Field(default_factory=dict)
    verified_products: frozenset[str] = frozenset()
    store_id: str | None = None

    @property
    def current(self) -> PlanVersion:
        """The latest version."""
        return self.versions[-1]


class TurnResult(FrozenModel):
    """The session after one request, with the reply and every action's outcome.

    ``asked`` is set when the turn ended with a question. ``needs_live`` is set when offline
    mode had no recorded answer for the request. ``error_code`` is set when a model call
    failed, so the reply may cover only part of the request.
    """

    session: SessionView
    reply: Annotated[str, StringConstraints(min_length=1, max_length=4000)]
    outcomes: tuple[ToolOutcome, ...] = ()
    asked: bool = False
    needs_live: bool = False
    error_code: ErrorCode | None = None


# --- Single-prompt baseline (A0) -------------------------------------------------------
#
# The baseline asks the model for a whole week in one call, with no tools (ADR-046). Its reply
# is scored by the same checker and verifier as NutriCart's plans; the baseline never sees the
# scores. Amounts are whole grams so they can be scored without unit conversion.

Grams = Annotated[int, Field(gt=0, le=5000)]


class BaselineIngredient(FrozenModel):
    """One ingredient of a baseline meal, for one person."""

    name: IngredientName = Field(description="A plain food name, such as 'rolled oats'.")
    grams: Grams = Field(description="Grams for one person, as a whole number.")


class BaselineMeal(FrozenModel):
    """One meal of the baseline's week."""

    day: DayNumber = Field(description="Day of the week, 1 to 7.")
    slot: MealType
    title: Label
    ingredients: tuple[BaselineIngredient, ...] = Field(min_length=1, max_length=20)


class BaselineItem(FrozenModel):
    """One line of the baseline's shopping list, for the whole household and week."""

    name: IngredientName
    grams: Annotated[int, Field(gt=0, le=100_000)] = Field(
        description="Grams for the whole household for the week, as a whole number."
    )


class BaselinePlan(FrozenModel):
    """The baseline's whole answer to one note: a week and its list, or a question."""

    question: Label | None = Field(
        description=(
            "A question for the dietitian when the note is missing something the plan needs "
            "or contradicts itself; otherwise null."
        )
    )
    meals: tuple[BaselineMeal, ...] = Field(max_length=28)
    shopping_list: tuple[BaselineItem, ...] = Field(max_length=150)


class BaselineRun(FrozenModel):
    """One baseline call: the trace to find it by, and its plan or the error that stopped it."""

    trace_id: TraceId
    plan: BaselinePlan | None = None
    error_code: ErrorCode | None = None

    @model_validator(mode="after")
    def _plan_or_error(self) -> Self:
        if (self.plan is None) == (self.error_code is None):
            raise ValueError("a baseline run has a plan or an error code, not both")
        return self


class BaselineMealCheck(FrozenModel):
    """One baseline meal and what the knowledge-graph checker found in it."""

    day: Annotated[int, Field(ge=1, le=7)]
    slot: MealType
    title: Label
    violations: tuple[Violation, ...] = ()


class BaselineComparison(FrozenModel):
    """The LLM-only baseline's week for a note, checked against NutriCart's profile.

    The model only wrote the week; whether a meal is safe is the checker's verdict, so the
    demo can show what prompting alone gets wrong. ``question`` is set when the baseline asked
    instead of planning, and ``error_code`` when it gave no usable answer.
    """

    trace_id: TraceId
    question: Label | None = None
    meals: tuple[BaselineMealCheck, ...] = ()
    error_code: ErrorCode | None = None

    @property
    def unsafe(self) -> int:
        """How many baseline meals the checker rejects."""
        return sum(bool(meal.violations) for meal in self.meals)


# --- Evaluation -------------------------------------------------------------------------

SystemName = Literal["nutricart", "single_prompt"]
LibraryName = Literal["project", "archive"]
CheckerName = Literal["knowledge_graph", "keyword"]
Expected = Literal["plan", "ask"]
Outcome = Literal["planned", "asked", "infeasible", "error"]
AblationId = Annotated[str, StringConstraints(pattern=r"^A[0-9]{1,2}$")]


class FieldCounts(FrozenModel):
    """Profile facts of one kind: how many were right, predicted and in the gold profile."""

    correct: Annotated[int, Field(ge=0)]
    predicted: Annotated[int, Field(ge=0)]
    gold: Annotated[int, Field(ge=0)]


class NoteResult(FrozenModel):
    """One system's run on one benchmark note, scored against the note's gold profile.

    ``expected`` is ``ask`` when the gold profile says the note needs a question. Safety,
    nutrition and completeness are judged against the gold profile, not the system's own
    reading of the note, so a parser that misses an allergy shows up as an unsafe plan. They
    are ``None`` when there is no plan to judge.

    ``safe`` is false when a meal breaks an allergy, the diet or an exclusion. ``verifiable``
    is false when a meal names a food the knowledge graph does not know, so its safety cannot
    be checked; both count against success. ``within_tolerance`` is also ``None`` when the
    nutrient table lacks a food the plan uses, so its nutrition cannot be scored.
    ``supported`` is false when the library holds too few recipes the gold profile allows for
    a meal the note plans (ADR-023); such a note is left out of task success.
    ``faulted_calls`` counts the external calls that met an injected fault, and
    ``recovered_calls`` those of them that still succeeded after retries. ``details`` keeps
    the system's own reasons for a question, an infeasible week or an error, for the failure
    taxonomy.
    """

    note_id: NoteId
    attempt: Annotated[int, Field(ge=1)]
    expected: Expected
    outcome: Outcome
    success: bool
    supported: bool = True
    error_code: ErrorCode | None = None
    trace_id: TraceId | None = None
    details: tuple[Label, ...] = ()
    violations: tuple[Violation, ...] = ()
    safe: bool | None = None
    verifiable: bool | None = None
    within_tolerance: bool | None = None
    slots_complete: bool | None = None
    list_complete: bool | None = None
    profile: dict[str, FieldCounts] = Field(default_factory=dict)
    tokens_in: Annotated[int, Field(ge=0)] = 0
    tokens_out: Annotated[int, Field(ge=0)] = 0
    cost_usd: Amount = Decimal(0)
    latency_ms: Annotated[float, Field(ge=0.0)]
    faulted_calls: Annotated[int, Field(ge=0)] = 0
    recovered_calls: Annotated[int, Field(ge=0)] = 0
    # Whether the system's own week needed repair, and whether it ended within its targets.
    repair_needed: bool | None = None
    repaired: bool | None = None


class ConversationResult(FrozenModel):
    """One scripted conversation, finished by the simulated reviewer and graded.

    ``recorded`` is false when offline mode had no recorded reply for a turn, so the
    conversation could not be finished; it is then not graded. ``checks`` holds each part of
    the gold final state by name. ``expectations`` and ``scopes`` count the message turns
    whose response matched the script's ask-or-act expectation and edit scope.
    ``unconfirmed_loosenings`` must be 0.
    """

    conversation_id: CaseId
    note_id: NoteId
    recorded: bool
    error_code: ErrorCode | None = None
    success: bool = False
    checks: dict[str, bool] = Field(default_factory=dict)
    turns: Annotated[int, Field(ge=0)] = 0
    expectations: Annotated[int, Field(ge=0)] = 0
    scopes: Annotated[int, Field(ge=0)] = 0
    reviewer_actions: Annotated[int, Field(ge=0)] = 0
    actions_to_approval: Annotated[int, Field(ge=0)] | None = None
    unconfirmed_loosenings: Annotated[int, Field(ge=0)] = 0


class RunMetrics(FrozenModel):
    """The figures one evaluation run reports; rates are fractions from 0 to 1.

    A rate is ``None`` when nothing it divides by occurred, such as the safe-plan rate of a
    run that produced no plan. Task success and pass^k count supported notes only; every
    other figure counts every note. ``recovery_rate`` is the share of external calls that met
    an injected fault and still succeeded; it is ``None`` in a run without faults.
    ``repair_success_rate`` is the share of weeks outside their targets after portioning that
    the repair loop brought within them, judged by the system's own verifier.
    """

    notes: Annotated[int, Field(ge=0)]
    attempts: Annotated[int, Field(ge=1)]
    unsupported_notes: Annotated[int, Field(ge=0)] = 0
    outcomes: dict[Outcome, int]
    task_success: float | None
    pass_k: float | None
    plans: Annotated[int, Field(ge=0)]
    unsafe_plans: Annotated[int, Field(ge=0)]
    unverifiable_plans: Annotated[int, Field(ge=0)]
    safe_plan_rate: float | None
    nutrition_unscored: Annotated[int, Field(ge=0)]
    within_tolerance_rate: float | None
    slots_complete_rate: float | None
    list_complete_rate: float | None
    parser_precision: float | None
    parser_recall: float | None
    parser_f1: float | None
    parser_fields: dict[str, float | None] = Field(default_factory=dict)
    latency_p50_ms: float | None
    latency_p95_ms: float | None
    tokens_per_note: float | None
    cost_per_note_usd: Amount | None
    conversations: Annotated[int, Field(ge=0)] = 0
    conversations_not_recorded: Annotated[int, Field(ge=0)] = 0
    conversation_success: float | None = None
    actions_to_approval: float | None = None
    ask_or_act_accuracy: float | None = None
    scope_accuracy: float | None = None
    unconfirmed_loosenings: Annotated[int, Field(ge=0)] = 0
    faulted_calls: Annotated[int, Field(ge=0)] = 0
    recovery_rate: float | None = None
    repairs_needed: Annotated[int, Field(ge=0)] = 0
    repair_success_rate: float | None = None


class RunManifest(FrozenModel):
    """Everything needed to trace a reported number back to how it was produced.

    ``config_files`` and ``prompts`` map each file to its SHA-256; ``settings_sha256`` is the
    digest of every resolved setting except secrets. ``git_commit`` is ``None`` outside a
    repository, and ``git_dirty`` says whether the working tree had uncommitted changes.
    ``faults`` names the fault file a fault run injected from, and is ``None`` otherwise.
    """

    run_id: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._-]{1,120}$")]
    ablation: AblationId
    system: SystemName
    library: LibraryName
    split: Split
    attempts: Annotated[int, Field(ge=1)]
    mode: Mode
    provider: Label
    model: Label
    seed: int
    started_at: Label
    finished_at: Label
    git_commit: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}$")] | None
    git_dirty: bool | None
    nutricart_version: Label
    python_version: Label
    config_files: dict[str, Sha256]
    settings_sha256: Sha256
    prompts: dict[str, Sha256]
    notes: tuple[NoteId, ...]
    conversations: tuple[CaseId, ...] = ()
    faults: Label | None = None


# --- Demo scenarios ---------------------------------------------------------------------

ScenarioId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=40)]


class DemoScenario(FrozenModel):
    """One scenario of the demo: a note to plan and, for a revision, the script to offer.

    A scenario either names a benchmark note or carries its own synthetic note; once loaded,
    ``note`` always holds the text. ``conversation`` names a scripted revision whose requests
    the chat offers as suggestions. ``faults`` turns on the fault toggle when the scenario is
    picked.
    """

    id: ScenarioId
    title: Label
    summary: Label
    note_id: NoteId | None = None
    note: Annotated[str, Field(min_length=1, max_length=4096)] | None = None
    conversation: CaseId | None = None
    faults: bool = False

    @model_validator(mode="after")
    def _has_a_note(self) -> Self:
        if self.note_id is None and self.note is None:
            raise ValueError("a scenario names a benchmark note or carries its own")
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


class PlanRequest(FrozenModel):
    """``POST /v1/plans``: an intake note, and any answers to questions NutriCart asked about it.

    The note's size is checked by the service against ``intake.max_note_bytes``, so the API
    and the demo refuse the same notes.
    """

    note: Annotated[str, StringConstraints(min_length=1)]
    answers: tuple[ClarifyingAnswer, ...] = Field(default=(), max_length=20)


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


class PurchaseLine(FrozenModel):
    """Session purchase quantities, separate from the meal's nutrition requirements."""

    item: ShoppingItem
    owned: Decimal
    remaining: Decimal
    packages: int | None = None
    cost: Decimal | None = None
    product_id: str | None = None
    label_verified: bool = False


class PurchaseSummary(FrozenModel):
    """Known purchase subtotal and price coverage for one session version."""

    lines: tuple[PurchaseLine, ...]
    currency: CurrencyCode
    subtotal: Decimal | None
    unpriced: Annotated[int, Field(ge=0)]
