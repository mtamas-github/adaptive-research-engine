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
    # An existing intent id or label from the discovery summary, or a new short label.
    intent: str | None = Field(default=None, max_length=80)


class QueryPlan(StrictModel):
    queries: list[PlannedQuery] = Field(max_length=20)


class CriterionAssessment(StrictModel):
    criterion_id: str
    state: Literal["answered", "partial", "unanswered"]
    answer: str = Field(min_length=1, max_length=5000)
    evidence_refs: list[str] = Field(max_length=100)
    gaps: list[str] = Field(max_length=10)
    next_queries: list[PlannedQuery] = Field(max_length=3)
    disconfirmation_examined: bool = False
    # Whether more searching is worth it, separate from coverage (``state``).
    further_search_value: Literal["high", "low", "none"] = "high"
    further_search_reason: str = Field(default="", max_length=400)


class LinkChoice(StrictModel):
    """An unread link the assessor chooses to open next (its request-local label)."""

    ref: str = Field(min_length=2, max_length=8)
    criterion_ids: list[str] = Field(max_length=20)
    reason: str = Field(max_length=400)


class RoundAssessment(StrictModel):
    criteria: list[CriterionAssessment] = Field(min_length=1, max_length=40)
    follow_links: list[LinkChoice] = Field(default_factory=list, max_length=6)


Classification = Literal["verified_fact", "supported_inference", "provisional", "contradictory"]


class ConsolidatedItem(StrictModel):
    """Statements kept as written (no text) or merged into one (text given)."""

    statement_ids: list[str] = Field(min_length=1, max_length=20)
    text: str | None = Field(default=None, max_length=12000)
    classification: Classification | None = None
    qualifications: list[str] | None = Field(default=None, max_length=20)


class ConsolidatedSection(StrictModel):
    title: str = Field(min_length=1, max_length=200)
    items: list[ConsolidatedItem] = Field(min_length=1, max_length=100)


class ConsolidatedTableRow(StrictModel):
    cells: list[str] = Field(min_length=1, max_length=8)
    statement_ids: list[str] = Field(min_length=1, max_length=20)


class ConsolidatedTable(StrictModel):
    title: str = Field(min_length=1, max_length=200)
    columns: list[str] = Field(min_length=2, max_length=8)
    rows: list[ConsolidatedTableRow] = Field(min_length=1, max_length=40)


class DroppedStatement(StrictModel):
    statement_id: str
    reason: Literal["duplicate", "superseded"]
    by: list[str] = Field(min_length=1, max_length=10)  # the statements that replace it


class ConsolidatedReport(StrictModel):
    answer: list[ConsolidatedItem] = Field(max_length=8)
    sections: list[ConsolidatedSection] = Field(max_length=40)
    tables: list[ConsolidatedTable] = Field(max_length=6)
    dropped: list[DroppedStatement] = Field(max_length=200)


__all__ = [
    "ConsolidatedReport",
    "CriterionAssessment",
    "ExtractionChoices",
    "PlannedQuery",
    "QueryPlan",
    "ResearchNarrative",
    "RoundAssessment",
    "VerificationChoices",
]
