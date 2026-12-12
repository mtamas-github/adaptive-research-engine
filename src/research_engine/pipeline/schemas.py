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
    # The request's gap labels (G1, G2, ...) this search serves.
    gap_refs: list[str] = Field(default_factory=list, max_length=10)


class LinkChoice(StrictModel):
    """An unread link to open next (its request-local label) and the gaps it serves."""

    ref: str = Field(min_length=2, max_length=8)
    gap_refs: list[str] = Field(min_length=1, max_length=10)
    reason: str = Field(max_length=400)


class ProposedCriterion(StrictModel):
    id: str = Field(min_length=1, max_length=20)
    text: str = Field(min_length=1, max_length=400)
    # Programme criterion ids this child criterion informs.
    contributes_to: list[str] = Field(min_length=1, max_length=8)


class ProposedInvestigation(StrictModel):
    """A bounded child investigation (programme briefs in propose mode only); a
    person approves it before anything is spent on it."""

    question: str = Field(min_length=1, max_length=500)
    criteria: list[ProposedCriterion] = Field(min_length=1, max_length=4)
    takes_over: list[str] = Field(default_factory=list, max_length=8)
    reason: str = Field(min_length=1, max_length=800)
    requested_usd: float = Field(gt=0, le=100)
    gap_refs: list[str] = Field(default_factory=list, max_length=10)


class ContinuationSuggestion(StrictModel):
    """An existing child investigation (its request label, for example "I1") to run
    again for the named gaps; a person decides and authorises."""

    ref: str = Field(min_length=2, max_length=8)
    reason: str = Field(min_length=1, max_length=600)
    gap_refs: list[str] = Field(default_factory=list, max_length=10)


class GapDisposition(StrictModel):
    """Why a gap gets no research work now."""

    gap_ref: str = Field(min_length=2, max_length=8)
    kind: Literal["needs_human_input", "not_publicly_available", "blocked", "no_further_approach"]
    reason: str = Field(min_length=1, max_length=400)


class GapDivision(StrictModel):
    """A gap too broad to act on, divided into narrower gaps that each name one
    thing to find; they keep its research history."""

    gap_ref: str = Field(min_length=2, max_length=8)
    parts: list[str] = Field(min_length=2, max_length=4)
    reason: str = Field(min_length=1, max_length=400)


class ResearchPlan(StrictModel):
    """The planner's answer for the gaps it was given: work or a disposition each."""

    queries: list[PlannedQuery] = Field(default_factory=list, max_length=20)
    follow_links: list[LinkChoice] = Field(default_factory=list, max_length=10)
    investigations: list[ProposedInvestigation] = Field(default_factory=list, max_length=4)
    continuations: list[ContinuationSuggestion] = Field(default_factory=list, max_length=4)
    dispositions: list[GapDisposition] = Field(default_factory=list, max_length=40)
    divisions: list[GapDivision] = Field(default_factory=list, max_length=10)


class GapReport(StrictModel):
    """A gap: ``continues`` is the label of the open gap it restates (G1, ...)."""

    text: str = Field(min_length=1, max_length=400)
    continues: str | None = Field(default=None, max_length=8)
    needs_human_input: bool = False


class CriterionAssessment(StrictModel):
    criterion_id: str
    state: Literal["answered", "partial", "unanswered"]
    answer: str = Field(min_length=1, max_length=5000)
    evidence_refs: list[str] = Field(max_length=100)
    gaps: list[GapReport] = Field(max_length=10)
    disconfirmation_examined: bool = False
    # Whether more research is worth it, separate from coverage (``state``).
    further_search_value: Literal["high", "low", "none"] = "high"
    further_search_reason: str = Field(default="", max_length=400)


class RoundAssessment(StrictModel):
    criteria: list[CriterionAssessment] = Field(min_length=1, max_length=40)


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
    "ResearchPlan",
    "ResearchNarrative",
    "RoundAssessment",
    "VerificationChoices",
]
