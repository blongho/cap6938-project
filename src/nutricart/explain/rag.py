# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Grounded plan explanations (retrieval-augmented generation over the plan's own facts).

The facts are retrieved from the checked plan, not from a search: the profile, every
planned recipe with its nutrition, the plan's totals against its targets, and the recipes
the knowledge-graph check rejected, each under a short id. The model writes sentences and
names the facts each one relies on. Code then checks every sentence and drops any that
cites nothing, cites an id it was not given, or states a number its facts do not contain.
The model never sees anything it could change, so an explanation cannot alter a plan.
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from decimal import Decimal
from typing import Final, get_args

from pydantic import ValidationError

from nutricart.agent.session import DAY_NAMES, meal_name
from nutricart.config import ExplainSettings, LlmSettings, NutritionSettings
from nutricart.domain.llm_schema import strict_json_schema
from nutricart.domain.models import (
    ClientProfile,
    ContextItem,
    DraftSentence,
    DroppedSentence,
    Explanation,
    ExplanationDraft,
    ExplanationSentence,
    IngredientNutrition,
    LLMMessage,
    LLMRequest,
    MealPlan,
    MealType,
    PlanResult,
    Recipe,
    Violation,
)
from nutricart.domain.vocabulary import ALLERGEN_LABELS, DIET_LABELS, RECIPE_TAG_LABELS
from nutricart.nutrition.verifier import recipe_per_serving
from nutricart.ports.llm import LLMProvider
from nutricart.prompts import combined_hash, load_prompt

# A fact id written in a sentence, such as "[M2]", "N1" or the agent's "[R]": removed from the
# text, since citations are shown beside it, and never read as a number.
_ID: Final = re.compile(r"\[[A-Z][0-9]{0,3}\]|\b[A-Z][0-9]{1,3}\b")
_NUMBER: Final = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?")
_ANGLES: Final = re.compile(r"[<>]")
_TAG_LABELS: Final[dict[str, str]] = {str(tag): label for tag, label in RECIPE_TAG_LABELS.items()}
_SENTENCE_END: Final = re.compile(r"(?<=[.!?])\s+")
_TEXT_MAX: Final = 600
_HUNDRED: Final = Decimal(100)
_SAFE: Final = (
    "Every planned recipe passed the final knowledge-graph re-check against the client's "
    "allergies, diet and excluded foods."
)
_SLOTS: Final[tuple[MealType, ...]] = get_args(MealType)
_RULE_WORDS: Final[Mapping[str, str]] = {
    "allergen": "an allergy",
    "diet": "the diet",
    "exclusion": "an excluded food",
    "unknown_ingredient": "an ingredient the knowledge graph does not know",
}


class Explainer:
    """Writes a plan's explanation with the language model and keeps only grounded sentences."""

    def __init__(
        self,
        llm: LLMProvider,
        table: Mapping[str, IngredientNutrition],
        *,
        explain: ExplainSettings,
        nutrition: NutritionSettings,
        llm_settings: LlmSettings,
    ) -> None:
        """Prepare the prompts and schema once; they are the same for every plan.

        Args:
            llm: The provider, already wrapped in the middleware chain.
            table: The nutrient table, for each recipe's nutrition per serving.
            explain: How many facts, sentences and citations.
            nutrition: The energy tolerance the verifier checked the week against.
            llm_settings: Model, sampling and token budget.
        """
        self._llm = llm
        self._table = table
        self._explain = explain
        self._tolerance = Decimal(str(nutrition.energy_tolerance_pct)).normalize()
        self._llm_settings = llm_settings
        system = load_prompt("explain_system.j2")
        self._facts_prompt = load_prompt("explain_facts.j2")
        self._prompt_hash = combined_hash(system, self._facts_prompt)
        self._system = system.render(
            max_sentences=explain.max_sentences, max_citations=explain.max_citations
        )
        self._schema = strict_json_schema(ExplanationDraft)

    @property
    def prompt_hash(self) -> str:
        """The hash of the templates an explanation is written from."""
        return self._prompt_hash

    def context(self, result: PlanResult, recipes: Mapping[str, Recipe]) -> tuple[ContextItem, ...]:
        """The facts an explanation may cite, built from an ``ok`` result only.

        Raises:
            ValueError: The result has no checked plan to explain.
        """
        if result.status != "ok" or result.plan is None or result.profile is None:
            raise ValueError("only an 'ok' plan can be explained")
        items = [ContextItem(id="P1", kind="profile", text=_profile_fact(result.profile))]
        items += _preference_facts(result.plan, result.profile, recipes)
        items += self._meal_facts(result.plan, recipes)
        items += _nutrition_facts(result.plan, result.profile, self._tolerance)
        # An ok result passed the final re-check with no violation; the model is told so
        # rather than left to infer safety from what the facts leave out.
        items.append(ContextItem(id="S1", kind="safety", text=_SAFE))
        items += _rejection_facts(result.rejected, recipes, self._explain.max_rejections)
        # Excluded foods and ingredient names began as note text: none may close the tags.
        return tuple(item.model_copy(update={"text": _ANGLES.sub("", item.text)}) for item in items)

    def explain(self, result: PlanResult, recipes: Mapping[str, Recipe]) -> Explanation:
        """Explain an ``ok`` result in grounded sentences.

        Raises:
            ValueError: The result has no checked plan to explain.
            ExternalServiceError: The language model failed after retries and fallback.
        """
        context = self.context(result, recipes)
        response = self._llm.complete(self.request(result, recipes))
        try:
            draft = ExplanationDraft.model_validate_json(response.text)
        except ValidationError:
            # A reply that is not the schema is no explanation; nothing in it is trusted.
            draft = ExplanationDraft(sentences=[])
        return ground(
            draft.sentences,
            context,
            max_sentences=self._explain.max_sentences,
            max_citations=self._explain.max_citations,
        )

    def request(self, result: PlanResult, recipes: Mapping[str, Recipe]) -> LLMRequest:
        """Build the exact request for execution or offline capability inspection."""
        context = self.context(result, recipes)
        return LLMRequest(
            model=self._llm_settings.model,
            messages=(
                LLMMessage(role="system", content=self._system),
                LLMMessage(role="user", content=self._facts_prompt.render(facts=context)),
            ),
            temperature=self._llm_settings.temperature,
            max_tokens=self._llm_settings.max_tokens,
            reasoning_effort=self._llm_settings.reasoning_effort,
            json_schema=self._schema,
            prompt_hash=self._prompt_hash,
        )

    def _meal_facts(self, plan: MealPlan, recipes: Mapping[str, Recipe]) -> list[ContextItem]:
        meals: dict[str, list[str]] = {}
        for meal in sorted(plan.slots, key=lambda m: (m.day, _SLOTS.index(m.slot))):
            meals.setdefault(meal.recipe_id, []).append(meal_name(meal.day, meal.slot))
        items = []
        for number, (recipe_id, when) in enumerate(meals.items(), start=1):
            recipe = recipes[recipe_id]
            per = recipe_per_serving(recipe, self._table)
            names = [line.name for line in recipe.ingredients]
            shown = names[: self._explain.max_ingredients]
            more = len(names) - len(shown)
            ingredients = _join(shown) + (f" and {more} more" if more else "")
            tags = _join(_TAG_LABELS.get(tag, tag).lower() for tag in sorted(recipe.tags))
            text = (
                f"{recipe.title} is planned for {_join(when)}. One serving gives "
                f"{per.kcal:.0f} kcal, {per.protein_g:.0f} g protein, {per.fat_g:.0f} g fat "
                f"and {per.carb_g:.0f} g carbohydrate. Ingredients: {ingredients}."
            )
            if tags:
                text += f" Tags: {tags}."
            items.append(ContextItem(id=f"M{number}", kind="meal", text=text))
        return items


def ground(
    sentences: Sequence[DraftSentence],
    context: Sequence[ContextItem],
    *,
    max_sentences: int,
    max_citations: int,
) -> Explanation:
    """Keep each sentence its cited facts support; record why the others were dropped.

    A sentence is kept when it cites at least one fact and at most ``max_citations``, every
    fact it cites exists, and every number it states appears in those facts. A sentence that
    needs many facts is a summary the model made up, such as "every recipe is high in
    protein"; the facts state each summary NutriCart checked. Ids written into the text are
    removed, since the citations are shown beside it.
    """
    facts = {item.id: item.text for item in context}
    kept: list[ExplanationSentence] = []
    dropped: list[DroppedSentence] = []
    for sentence in sentences:
        text = " ".join(_ID.sub("", sentence.text).split())[:_TEXT_MAX]
        cites = tuple(dict.fromkeys(cite.strip().strip("[]") for cite in sentence.cites))
        if not text:
            continue
        if not cites:
            dropped.append(DroppedSentence(text=text, reason="no_citation"))
        elif any(cite not in facts for cite in cites):
            dropped.append(DroppedSentence(text=text, reason="unknown_citation"))
        elif len(cites) > max_citations:
            dropped.append(DroppedSentence(text=text, reason="too_many_citations"))
        elif not numbers(text) <= numbers(" ".join(facts[cite] for cite in cites)):
            dropped.append(DroppedSentence(text=text, reason="unsupported_number"))
        elif len(kept) >= max_sentences:
            dropped.append(DroppedSentence(text=text, reason="over_limit"))
        else:
            kept.append(ExplanationSentence(text=text, cites=cites))
    return Explanation(sentences=tuple(kept), context=tuple(context), dropped=tuple(dropped))


def numbers(text: str) -> frozenset[Decimal]:
    """Every number written in ``text``, so "1,500" and "1500.0" count as the same one."""
    return frozenset(
        Decimal(match.replace(",", "")).normalize() for match in _NUMBER.findall(_ID.sub("", text))
    )


def supported_reply(reply: str, sources: Iterable[str]) -> tuple[str, int]:
    """The reply without any sentence that states a number none of ``sources`` contains.

    Returns:
        The kept text and how many sentences were dropped.
    """
    known = numbers(" ".join(sources))
    sentences = [part for part in _SENTENCE_END.split(reply.strip()) if part]
    kept = [sentence for sentence in sentences if numbers(sentence) <= known]
    return " ".join(kept), len(sentences) - len(kept)


def _profile_fact(profile: ClientProfile) -> str:
    allergies = _join(ALLERGEN_LABELS[a].lower() for a in sorted(profile.allergens))
    exclusions = _join(sorted(profile.exclusions))
    preferences = _join(RECIPE_TAG_LABELS[t].lower() for t in sorted(profile.preferences))
    meals = _join(f"{slot} on {days} days" for slot, days in profile.meal_slots.items())
    return (
        f"The client follows the {DIET_LABELS[profile.diet].lower()} diet with a target of "
        f"{profile.kcal_per_day} kcal a day per person, and each meal serves "
        f"{profile.servings}. Allergies: {allergies or 'none'}. Excluded foods: "
        f"{exclusions or 'none'}. Preferences: {preferences or 'none'}. Planned: {meals}."
    )


def _preference_facts(
    plan: MealPlan, profile: ClientProfile, recipes: Mapping[str, Recipe]
) -> list[ContextItem]:
    if not profile.preferences:
        return []
    planned = {meal.recipe_id for meal in plan.slots}
    matching = sum(bool(profile.preferences & recipes[r].tags) for r in planned)
    labels = _join(_TAG_LABELS.get(tag, tag).lower() for tag in sorted(profile.preferences))
    text = (
        f"{matching} of the {len(planned)} planned recipes carry a tag the client prefers "
        f"({labels}). Preferences rank recipes; they never exclude one."
    )
    return [ContextItem(id="P2", kind="profile", text=text)]


def _nutrition_facts(
    plan: MealPlan, profile: ClientProfile, tolerance: Decimal
) -> list[ContextItem]:
    """Energy against its targets, with every comparison already made by code."""
    totals = plan.totals
    target = (
        sum((day.target_kcal for day in plan.days), Decimal(0)) / len(plan.days)
        if plan.days
        else Decimal(profile.kcal_per_day)
    )
    change = (totals.kcal - target) / target * _HUNDRED
    inside = "inside" if abs(change) <= tolerance else "outside"
    share = target / Decimal(profile.kcal_per_day) * _HUNDRED
    carried = (
        f"the {share:.0f}% of the client's {profile.kcal_per_day} kcal day that the planned "
        "meals carry"
        if share.quantize(Decimal(1)) < _HUNDRED
        else "the client's daily target"
    )
    items = [
        ContextItem(
            id="N1",
            kind="nutrition",
            text=(
                f"The average day gives {totals.kcal:.0f} kcal per person against a target of "
                f"{target:.0f} kcal, {carried}. That is {change:+.1f}%, {inside} the "
                f"{tolerance:f}% energy tolerance. The average day also gives "
                f"{totals.protein_g:.0f} g protein, {totals.fat_g:.0f} g fat and "
                f"{totals.carb_g:.0f} g carbohydrate."
            ),
        )
    ]
    if plan.days:
        days = "; ".join(
            f"{DAY_NAMES[day.day - 1]} {day.totals.kcal:.0f} of {day.target_kcal:.0f} kcal"
            for day in plan.days
        )
        items.append(
            ContextItem(id="N2", kind="nutrition", text=f"Energy by day, per person: {days}.")
        )
        low = min(plan.days, key=lambda day: day.totals.kcal)
        high = max(plan.days, key=lambda day: day.totals.kcal)
        outside = sum(
            abs(day.totals.kcal - day.target_kcal) > day.target_kcal * tolerance / _HUNDRED
            for day in plan.days
        )
        spread = (
            f"Every day is within {tolerance:f}% of its own target"
            if not outside
            else f"{outside} day(s) are more than {tolerance:f}% from their target"
        )
        items.append(
            ContextItem(
                id="N3",
                kind="nutrition",
                text=(
                    f"{spread}. The lowest day is {DAY_NAMES[low.day - 1]} at "
                    f"{low.totals.kcal:.0f} kcal and the highest {DAY_NAMES[high.day - 1]} "
                    f"at {high.totals.kcal:.0f} kcal."
                ),
            )
        )
    rounds = (
        f"The planner needed {plan.repair_rounds} repair round(s), swapping meals on days "
        "outside the energy tolerance, before every day passed."
        if plan.repair_rounds
        else "Every day passed the energy check without a repair round."
    )
    items.append(ContextItem(id="N4", kind="nutrition", text=rounds))
    return items


def _rejection_facts(
    rejected: Sequence[Violation], recipes: Mapping[str, Recipe], limit: int
) -> list[ContextItem]:
    """How many recipes the check rejected, then one fact per recipe, most varied first."""
    first: dict[str, Violation] = {}
    for violation in rejected:
        first.setdefault(violation.recipe_id, violation)
    count = (
        f"The knowledge-graph check rejected {len(first)} of the recipes retrieved for this "
        f"client{'; the most varied reasons follow' if first and limit else ''}."
        if first
        else "The knowledge-graph check rejected none of the recipes retrieved for this client."
    )
    seen: set[tuple[str, str]] = set()
    varied: list[Violation] = []
    repeated: list[Violation] = []
    for violation in first.values():
        key = (violation.rule, violation.ingredient)
        (repeated if key in seen else varied).append(violation)
        seen.add(key)
    items = [ContextItem(id="X0", kind="rejection", text=count)]
    for number, violation in enumerate([*varied, *repeated][:limit], start=1):
        recipe = recipes.get(violation.recipe_id)
        title = recipe.title if recipe is not None else violation.recipe_id
        path = " → ".join(violation.kg_path)
        text = (
            f"The knowledge-graph check rejected {title} for "
            f"{_RULE_WORDS.get(violation.rule, violation.rule)}: its ingredient "
            f"'{violation.ingredient}' leads to {path}."
        )
        items.append(ContextItem(id=f"X{number}", kind="rejection", text=text))
    return items


def _join(items: Iterable[str]) -> str:
    listed = list(items)
    if len(listed) <= 1:
        return "".join(listed)
    return f"{', '.join(listed[:-1])} and {listed[-1]}"
