"""Bounded factual review and evidence-labelled report contracts."""

from typing import Literal

from pydantic import Field

from research_engine.agents.acquisition import SearchQuery
from research_engine.agents.schemas import ResearchGap
from research_engine.config_base import StrictModel


class EvidenceConflict(StrictModel):
    supporting_evidence_id: str
    opposing_evidence_id: str
    text: str = Field(min_length=1, max_length=2000)


class FactualReview(StrictModel):
    processed_claim_ids: list[str] = Field(max_length=200)
    gaps: list[ResearchGap] = Field(max_length=30)
    contradictions: list[EvidenceConflict] = Field(max_length=30)
    inspect_evidence_ids: list[str] = Field(max_length=30)
    critical_blocker: bool
    needs_human: bool
    rationale: str = Field(max_length=4000)


class CoverageReview(StrictModel):
    requirement_id: str
    covered_input_ids: list[str] = Field(max_length=500)
    satisfied: bool
    evidence_ids: list[str] = Field(max_length=1000)
    gaps: list[str] = Field(max_length=50)
    human_questions: list[str] = Field(max_length=30)
    followup_queries: list[SearchQuery] = Field(max_length=30)
    additional_research_justified: bool
    rationale: str = Field(max_length=4000)


class ReportStatement(StrictModel):
    claim_id: str
    evidence_ids: list[str] = Field(max_length=100)
    classification: Literal[
        "verified",
        "verified_original_statement",
        "provisional",
        "contradictory",
        "inference",
        "assumption",
    ]


class ReportSection(StrictModel):
    title: str = Field(min_length=1, max_length=300)
    statements: list[ReportStatement] = Field(max_length=100)


class QuestionGap(StrictModel):
    key: str = Field(min_length=1, max_length=120)
    text: str = Field(min_length=1, max_length=2000)
    human_only: bool


class QuestionAssessment(StrictModel):
    requirement_id: str
    state: Literal["supported", "partial", "unresolved"]
    provisional_answer: str = Field(min_length=1, max_length=5000)
    supporting_evidence_ids: list[str] = Field(max_length=40)
    gaps: list[QuestionGap] = Field(max_length=20)
    followup_queries: list[SearchQuery] = Field(max_length=8)
    additional_research_justified: bool
