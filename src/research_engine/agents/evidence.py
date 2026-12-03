"""ID-only model contracts. Exact original text is bound by application code."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from research_engine.config_base import StrictModel

ClaimKind = Literal[
    "direct",
    "inference",
    "assertion",
    "reported_unverified",
    "hypothesis",
    "assumption",
    "estimate",
    "strategic_preference",
]


class ReferenceChoice(StrictModel):
    passage_id: str
    stance: Literal["supporting", "opposing"]


class ClaimChoice(StrictModel):
    text: str = Field(min_length=1, max_length=12000)
    kind: ClaimKind
    requirement_ids: list[str] = Field(min_length=1, max_length=50)
    applicable_jurisdictions: list[str] = Field(max_length=30)
    legal_origin: str | None
    time_period: str | None
    units: str | None
    denominator: str | None
    references: list[ReferenceChoice] = Field(max_length=30)


class PassageOutcome(StrictModel):
    passage_id: str
    languages: list[str] = Field(min_length=1, max_length=20)
    material: bool
    status: Literal["complete", "incomplete"]
    rationale: str


class ExtractionChoices(StrictModel):
    claims: list[ClaimChoice] = Field(max_length=100)
    passages: list[PassageOutcome] = Field(max_length=200)
    overflow: bool
    unresolved_questions: list[str] = Field(max_length=100)


class EvidenceVerdict(StrictModel):
    supported: bool
    jurisdiction_matches: bool
    scope_matches: bool
    time_matches: bool
    original_source: bool
    rationale: str
    evidence_id: str
    applicable_jurisdictions: list[str] = Field(max_length=30)


class VerificationChoices(StrictModel):
    verdicts: list[EvidenceVerdict] = Field(max_length=30)
