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
    # Context labels (C1, ...) the claim relies on besides its cited passages.
    context_refs: list[str] = Field(default_factory=list, max_length=20)


class PassageOutcome(StrictModel):
    passage_id: str
    languages: list[str] = Field(min_length=1, max_length=20)
    material: bool
    status: Literal["complete", "incomplete"]
    rationale: str


class ReusedClaim(StrictModel):
    """A claim already verified from these passages (label K1, ...) that is material
    to the listed criteria: reused as it is, without writing or verifying it again."""

    ref: str = Field(min_length=2, max_length=8)
    requirement_ids: list[str] = Field(min_length=1, max_length=20)


class ExtractionChoices(StrictModel):
    claims: list[ClaimChoice] = Field(max_length=100)
    passages: list[PassageOutcome] = Field(max_length=200)
    overflow: bool
    unresolved_questions: list[str] = Field(max_length=100)
    reused_claims: list[ReusedClaim] = Field(default_factory=list, max_length=100)


class EvidenceVerdict(StrictModel):
    supported: bool
    jurisdiction_matches: bool
    scope_matches: bool
    time_matches: bool
    original_source: bool
    rationale: str
    evidence_id: str
    applicable_jurisdictions: list[str] = Field(max_length=30)
    # Context labels (C1, ...) of this link that the verdict relied on.
    context_refs: list[str] = Field(default_factory=list, max_length=20)
    # How this passage bears on the claim: it establishes the whole claim alone
    # (independent), it establishes it only together with the other passages of its
    # evidence set (collective), it establishes part of it (partial), it contradicts
    # it, or it does not bear on it (insufficient). None in verdicts made before
    # evidence sets existed.
    support: (
        Literal["independent", "collective", "partial", "contradicts", "insufficient"] | None
    ) = None


class SetVerdict(StrictModel):
    """Whether the passages of one evidence set (S1, ...) together establish its claim."""

    set_id: str
    supported: bool
    jurisdiction_matches: bool
    scope_matches: bool
    time_matches: bool
    # The links of the set whose passages are needed for the claim.
    evidence_ids: list[str] = Field(max_length=10)
    rationale: str


class VerificationChoices(StrictModel):
    verdicts: list[EvidenceVerdict] = Field(max_length=30)
    sets: list[SetVerdict] = Field(default_factory=list, max_length=30)
