# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Ports: the typed ``Protocol`` boundaries between the core and everything it depends on.

Protocols are structural, so a third-party adapter type-checks without inheriting from a
project class (implementation plan §13.3).
"""

from nutricart.ports.checker import Checker
from nutricart.ports.commerce import CommercePort
from nutricart.ports.llm import LLMProvider
from nutricart.ports.nutrients import NutrientSource
from nutricart.ports.retrieval import Reranker, Retriever
from nutricart.ports.step import Step

__all__ = [
    "Checker",
    "CommercePort",
    "LLMProvider",
    "NutrientSource",
    "Reranker",
    "Retriever",
    "Step",
]
