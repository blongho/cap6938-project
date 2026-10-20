# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""A grounded explanation keeps only sentences its cited facts support, numbers included."""

from decimal import Decimal

import pytest
from pydantic import ValidationError

from nutricart.domain.models import ContextItem, DraftSentence, PlanResult
from nutricart.explain.rag import ground, numbers, supported_reply

CONTEXT = (
    ContextItem(id="P1", kind="profile", text="The client has a target of 1,800 kcal a day."),
    ContextItem(
        id="M1", kind="meal", text="Lentil soup is planned for Monday dinner. 420 kcal, 21 g."
    ),
    ContextItem(id="N1", kind="nutrition", text="The average day gives 1793 kcal."),
    ContextItem(id="X0", kind="rejection", text="The check rejected none of the recipes."),
)


def draft(text: str, *cites: str) -> DraftSentence:
    return DraftSentence(text=text, cites=list(cites))


def test_a_sentence_its_facts_support_is_kept_with_its_citations() -> None:
    explanation = ground(
        [draft("Monday's lentil soup gives 420 kcal and 21 g protein.", "M1")],
        CONTEXT,
        max_sentences=8,
        max_citations=3,
    )
    [sentence] = explanation.sentences
    assert sentence.cites == ("M1",)
    assert explanation.dropped == ()
    assert explanation.context == CONTEXT


@pytest.mark.parametrize(
    ("sentence", "reason"),
    [
        (draft("The week suits her well."), "no_citation"),
        (draft("The soup is cheap.", "M9"), "unknown_citation"),
        # A claim that needs many facts is a summary nobody checked.
        (draft("Every meal is soup.", "P1", "M1", "N1", "X0"), "too_many_citations"),
        (draft("The soup gives 450 kcal.", "M1"), "unsupported_number"),
        # A number from another fact still counts as unsupported: it must be in what is cited.
        (draft("The soup gives 1793 kcal.", "M1"), "unsupported_number"),
    ],
)
def test_an_unsupported_sentence_is_dropped_with_its_reason(
    sentence: DraftSentence, reason: str
) -> None:
    explanation = ground([sentence], CONTEXT, max_sentences=8, max_citations=3)
    assert explanation.sentences == ()
    [dropped] = explanation.dropped
    assert dropped.reason == reason


def test_ids_in_the_text_are_removed_and_never_read_as_numbers() -> None:
    explanation = ground(
        [draft("The target is 1800 kcal [P1], and N1 says the day gives 1,793 kcal.", "P1", "N1")],
        CONTEXT,
        max_sentences=8,
        max_citations=3,
    )
    [sentence] = explanation.sentences
    assert "[P1]" not in sentence.text
    assert sentence.cites == ("P1", "N1")


def test_sentences_past_the_limit_are_dropped() -> None:
    sentences = [draft("The soup is planned.", "M1")] * 3
    explanation = ground(sentences, CONTEXT, max_sentences=2, max_citations=3)
    assert len(explanation.sentences) == 2
    assert [item.reason for item in explanation.dropped] == ["over_limit"]


def test_numbers_are_compared_by_value() -> None:
    assert numbers("1,500 kcal, 1500.0 kcal and 30 g") == {Decimal(1500), Decimal(30)}
    assert numbers("[M12] and N3 cite facts") == frozenset()


def test_an_agent_answer_loses_only_the_sentence_with_an_unknown_number() -> None:
    kept, dropped = supported_reply(
        "Thursday dinner gives 640 kcal [R]. It has 35 g protein.",
        ["[R] Thursday dinner is Chili: 640 kcal and 31 g protein per person."],
    )
    assert kept == "Thursday dinner gives 640 kcal [R]."
    assert dropped == 1


def test_only_an_ok_result_may_carry_an_explanation() -> None:
    explanation = ground([], CONTEXT, max_sentences=8, max_citations=3)
    with pytest.raises(ValidationError):
        PlanResult(
            status="infeasible",
            trace_id="0" * 32,
            details=("Too few dinners.",),
            explanation=explanation,
        )
