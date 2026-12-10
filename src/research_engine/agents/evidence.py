"""ID-only model contracts. Exact original text is bound by application code."""

from __future__ import annotations

from copy import deepcopy
from typing import Any, Literal

from pydantic import BaseModel, Field

from research_engine.agents.answers import QuestionAssessment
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


def pack_references(role: str, context: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    """Bind only the supplied eligible fields. The reverse map stays in the request receipt."""
    packed = deepcopy(context)
    labels: dict[str, str] = {}

    def label(identifier: str, prefix: str) -> str:
        return labels.setdefault(identifier, f"{prefix}{len(labels) + 1}")

    if role == "acquisition_coverage":
        for row in packed.get("support", []):
            for link in row["evidence"]:
                link["id"] = label(link["id"], "E")
        packed["reference_contract"] = "Return only local E labels from support[].evidence[].id."
    else:
        for passage in packed["passages"]:
            passage["passage_id"] = label(passage["passage_id"], "P")
        adjacent = packed.get("adjacent_passages", {})
        allowed = packed.get("referenceable_adjacent_passage_ids", [])
        if not set(allowed) <= adjacent.keys():
            raise ValueError("Referenceable adjacent passage is absent from the supplied request")
        for identifier in allowed:
            label(identifier, "P")
        packed["adjacent_passages"] = {labels.get(i, i): row for i, row in adjacent.items()}
        packed["referenceable_adjacent_passage_ids"] = [labels[i] for i in allowed]
        repair = packed.get("repair_items")
        if repair:
            repair["main_passage_ids"] = [labels[i] for i in repair["main_passage_ids"]]
            for claim in repair["claims"]:
                for ref in claim["references"]:
                    ref["passage_id"] = labels.get(ref["passage_id"], "invalid")
        packed["reference_contract"] = (
            "Use local P labels for passage references. Report outcomes only for main passages."
        )
    return packed, {short: identifier for identifier, short in labels.items()}


def resolve_references(value: BaseModel, bindings: dict[str, str]) -> list[str]:
    """Unknown labels remain invalid items for the existing strict validator and salvage."""
    unknown = []

    def resolve(identifier: str) -> str:
        if identifier in bindings:
            return bindings[identifier]
        unknown.append(identifier)
        return f"unbound:{identifier}"

    if isinstance(value, ExtractionChoices):
        for claim in value.claims:
            for ref in claim.references:
                ref.passage_id = resolve(ref.passage_id)
        for passage in value.passages:
            passage.passage_id = resolve(passage.passage_id)
    elif isinstance(value, QuestionAssessment):
        value.supporting_evidence_ids = [resolve(i) for i in value.supporting_evidence_ids]
    return unknown
