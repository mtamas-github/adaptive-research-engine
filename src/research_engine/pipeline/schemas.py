"""Model response schemas. Extraction, verification and narrative reuse the kept
contracts from ``agents``; planning and assessment are new and smaller.

All IDs in responses are request-local labels; the application binds them.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from research_engine.agents.answers import ResearchNarrative
from research_engine.agents.evidence import ExtractionChoices, VerificationChoices
from research_engine.config_base import StrictModel


class PlannedQuery(StrictModel):
    text: str = Field(min_length=1, max_length=400)
    language: str = Field(min_length=2, max_length=8)
    criterion_ids: list[str] = Field(min_length=1, max_length=20)


class QueryPlan(StrictModel):
    queries: list[PlannedQuery] = Field(max_length=20)


class CriterionAssessment(StrictModel):
    criterion_id: str
    state: Literal["answered", "partial", "unanswered"]
    answer: str = Field(min_length=1, max_length=5000)
    evidence_refs: list[str] = Field(max_length=40)
    gaps: list[str] = Field(max_length=10)
    next_queries: list[PlannedQuery] = Field(max_length=3)
    disconfirmation_examined: bool = False


class RoundAssessment(StrictModel):
    criteria: list[CriterionAssessment] = Field(min_length=1, max_length=40)


__all__ = [
    "CriterionAssessment",
    "ExtractionChoices",
    "PlannedQuery",
    "QueryPlan",
    "ResearchNarrative",
    "RoundAssessment",
    "VerificationChoices",
]
