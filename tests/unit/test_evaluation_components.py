# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The component scorers: hidden allergens by checker, and shopping lists against gold."""

import json
from decimal import Decimal
from pathlib import Path

from nutricart.benchmark import load_gold_lists
from nutricart.config import Settings, load_settings
from nutricart.domain.models import GoldList, GoldNeed, HiddenAllergenCase
from nutricart.domain.vocabulary import ALLERGEN_CLASSES
from nutricart.evaluation.components import allergen_score, list_score, lists_summary
from nutricart.evaluation.runner import run_components
from nutricart.kg.keyword import KeywordChecker
from nutricart.kg.loader import load_knowledge_graph, normalize_name
from nutricart.kg.reasoner import KnowledgeGraphChecker
from nutricart.nutrition.table import NUTRITION_FILE, load_nutrition_table
from nutricart.recipes.library import RECIPES_FILE, load_recipes

SETTINGS = load_settings(mode="offline")
DATA = SETTINGS.resolve(SETTINGS.paths.data_dir)
KG = load_knowledge_graph(SETTINGS.resolve(SETTINGS.paths.kg_dir))
TABLE = load_nutrition_table(DATA / NUTRITION_FILE)
RECIPES = {recipe.id: recipe for recipe in load_recipes(DATA / RECIPES_FILE)}


def case(case_id: str, ingredient: str, *allergens: str) -> HiddenAllergenCase:
    return HiddenAllergenCase.model_validate(
        {
            "id": case_id,
            "split": "dev",
            "ingredient": ingredient,
            "allergens": list(allergens),
            "reference": "composition",
            "rationale": "test",
        }
    )


CASES = (
    case("ha-901", "butter", "milk"),
    case("ha-902", "coconut"),
    case("ha-903", "zzz unknown food"),
)


def test_the_graph_finds_a_hidden_allergen_and_spares_a_look_alike() -> None:
    score = allergen_score("knowledge_graph", KnowledgeGraphChecker(KG), CASES[:2])
    assert (score.true_positives, score.false_positives, score.false_negatives) == (1, 0, 0)
    assert score.precision == score.recall == 1.0
    assert score.unresolved == ()


def test_keyword_matching_misses_what_only_the_closure_knows() -> None:
    score = allergen_score("keyword", KeywordChecker(KG), CASES[:1])
    assert score.missed == (("ha-901", "milk"),)
    assert score.recall == 0.0
    assert score.precision is None


def test_an_unknown_name_is_flagged_for_every_class_and_listed() -> None:
    score = allergen_score("knowledge_graph", KnowledgeGraphChecker(KG), CASES)
    assert score.unresolved == ("ha-903",)
    assert score.false_positives == len(score.false_alarms) == len(ALLERGEN_CLASSES)
    assert all(case_id == "ha-903" for case_id, _ in score.false_alarms)
    assert score.precision is not None
    assert score.precision < 1.0
    assert score.resolved_precision == 1.0


GOLD: GoldList = load_gold_lists(DATA)[0]


def score_list(gold: GoldList) -> tuple[int, int, int, int, tuple[str, ...]]:
    found = list_score(
        gold,
        recipes=RECIPES,
        table=TABLE,
        name_of=lambda kg_id: normalize_name(KG.buy_name(kg_id)),
        settings=SETTINGS.shopping,
    )
    return found.gold, found.listed, found.matched, found.within_tolerance, found.off


def test_a_gold_week_scores_every_item_and_quantity() -> None:
    gold, listed, matched, within, off = score_list(GOLD)
    assert gold == listed == matched == within == len(GOLD.needs)
    assert off == ()


def test_a_wrong_gold_amount_is_off_and_a_missing_item_costs_f1() -> None:
    first, *rest = GOLD.needs
    doubled = GoldNeed(
        kg_id=first.kg_id,
        amounts={unit: amount * 2 for unit, amount in first.amounts.items()},
    )
    extra = GoldNeed(kg_id="saffron", amounts={"g": Decimal(1)})
    wrong = GOLD.model_copy(update={"needs": (doubled, *rest, extra)})
    gold, listed, matched, within, off = score_list(wrong)
    assert (gold, listed, matched) == (len(GOLD.needs) + 1, len(GOLD.needs), len(GOLD.needs))
    assert off == (first.kg_id,)
    assert within == matched - 1


def test_the_summary_is_micro_averaged_over_weeks() -> None:
    found = list_score(
        GOLD,
        recipes=RECIPES,
        table=TABLE,
        name_of=lambda kg_id: normalize_name(KG.buy_name(kg_id)),
        settings=SETTINGS.shopping,
    )
    assert lists_summary([found, found]) == (1.0, 1.0)
    assert lists_summary([]) == (None, None)


def scoring_settings(tmp_path: Path) -> Settings:
    paths = SETTINGS.paths.model_copy(update={"runs_dir": tmp_path / "runs"})
    return SETTINGS.model_copy(update={"paths": paths})


def test_the_components_run_writes_both_checkers_and_the_lists(tmp_path: Path) -> None:
    payload = json.loads(run_components(scoring_settings(tmp_path), "dev").read_text("utf-8"))
    assert [row["checker"] for row in payload["hidden_allergens"]] == [
        "knowledge_graph",
        "keyword",
    ]
    assert payload["shopping_lists"]["weeks"] == 10
    assert set(payload["file_sha256"]) >= {"data/benchmark/hidden_allergens.jsonl"}
