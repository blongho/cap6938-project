# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The hybrid linker weighs words, meaning and data type, and needs every similarity."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from nutricart.config import HybridLinkerSettings, Settings
from nutricart.domain.errors import ConfigError
from nutricart.nutrition.hybrid import (
    SIMILARITY_FILE,
    HybridLinker,
    lexical,
    load_similarity,
    render_similarity,
)
from nutricart.nutrition.linker import Linker
from nutricart.nutrition.similarity import recorded_pairs, similarities
from tests.support import HashingEmbedder, ScriptedNutrients, hits

CRUMBS = hits(
    "cracker crumbs",
    (1, "Crackers, standard snack-type, regular"),
    (2, "Bread, crumbs, dry, grated, plain"),
    (3, "Crackers, saltines (includes oyster, soda, soup)", "Foundation"),
)
SIMILARITY = {
    ("cracker crumbs", "Crackers, standard snack-type, regular"): 0.8,
    ("cracker crumbs", "Bread, crumbs, dry, grated, plain"): 0.7,
    ("cracker crumbs", "Crackers, saltines (includes oyster, soda, soup)"): 0.75,
}


def linker(settings: Settings, similarity: dict[tuple[str, str], float]) -> HybridLinker:
    return HybridLinker(
        ScriptedNutrients({"cracker crumbs": CRUMBS}),
        data_types=settings.nutrition.data_types,
        search_limit=25,
        settings=settings.nutrition.hybrid,
        similarity=similarity,
    )


def test_the_hybrid_linker_finds_what_the_naive_one_cannot(settings: Settings) -> None:
    naive = Linker(
        ScriptedNutrients({"cracker crumbs": CRUMBS}),
        data_types=settings.nutrition.data_types,
        search_limit=25,
        min_score=settings.nutrition.min_link_score,
    )
    assert naive.candidates(["cracker crumbs"], canned=False) == ()
    ranked = linker(settings, SIMILARITY).candidates(["cracker crumbs"], canned=False)
    assert ranked
    assert ranked[0].candidate.fdc_id == 1


def test_the_weights_decide_the_order(settings: Settings) -> None:
    meaning_only = settings.nutrition.hybrid.model_copy(
        update={"lexical_weight": 0.0, "semantic_weight": 1.0, "prior_weight": 0.0}
    )
    flipped = {**SIMILARITY, ("cracker crumbs", "Bread, crumbs, dry, grated, plain"): 0.95}
    hybrid = HybridLinker(
        ScriptedNutrients({"cracker crumbs": CRUMBS}),
        data_types=settings.nutrition.data_types,
        search_limit=25,
        settings=meaning_only,
        similarity=flipped,
    )
    assert hybrid.candidates(["cracker crumbs"], canned=False)[0].candidate.fdc_id == 2


def test_a_hit_without_a_similarity_fails_closed(settings: Settings) -> None:
    with pytest.raises(ConfigError, match="similarity"):
        linker(settings, {}).candidates(["cracker crumbs"], canned=False)


def test_lexical_prefers_the_raw_form() -> None:
    raw = lexical("banana", "Bananas, raw", canned=False)
    cooked = lexical("banana", "Bananas, dehydrated, or banana powder", canned=False)
    assert raw > cooked


def test_similarities_round_trip_through_their_file(tmp_path: Path) -> None:
    pairs = [("banana", "Bananas, raw"), ("banana", "Plantains, raw")]
    scores = similarities(pairs, HashingEmbedder())
    assert all(-1.0 <= value <= 1.0 for value in scores.values())
    path = tmp_path / "similarity.jsonl"
    path.write_text(render_similarity(scores), encoding="utf-8")
    loaded = load_similarity(path)
    assert set(loaded) == set(scores)


def test_hybrid_settings_are_bounded() -> None:
    with pytest.raises(ValidationError, match="lexical_weight"):
        HybridLinkerSettings(
            lexical_weight=1.5,
            semantic_weight=0.0,
            prior_weight=0.0,
            data_type_priors={},
            min_score=0.0,
        )


def test_every_recorded_search_hit_has_a_similarity() -> None:
    root = Path(__file__).resolve().parents[2]
    recorded = set(recorded_pairs(root / "data" / "fixtures"))
    missing = recorded - set(load_similarity(root / "data" / SIMILARITY_FILE))
    assert not missing, "a recorded search is new: run `uv run nox -s index`"
