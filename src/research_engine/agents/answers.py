"""Bounded factual review and evidence-labelled report contracts."""

from typing import Any, Literal

from pydantic import Field, SkipValidation, field_serializer

from research_engine.agents.schemas import ResearchGap
from research_engine.config_base import StrictModel


class SearchQuery(StrictModel):
    query: str = Field(min_length=3, max_length=400)
    requirement_ids: list[str] = Field(min_length=1, max_length=50)
    language: str = Field(
        min_length=2,
        max_length=40,
        description="One exact value from trusted scope.languages; no language names, aliases or combined values",
    )
    jurisdiction: str = Field(
        min_length=1,
        max_length=100,
        description="One exact operational jurisdiction from trusted scope.jurisdictions; describe other legal origins/applicability in query text",
    )
    source_type: str = Field(min_length=1, max_length=100)
    intent: Literal["support", "disconfirm", "original", "human_followup"]
    preferred_domains: list[str] = Field(default_factory=list, max_length=100)
    restricted_domains: list[str] = Field(default_factory=list, max_length=100)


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


class QuestionGap(StrictModel):
    key: str = Field(min_length=1, max_length=120)
    text: str = Field(min_length=1, max_length=2000)
    human_only: bool
    material: bool = Field(
        default=True,
        description="True only for an unresolved issue that prevents this criterion's answer from being supported; ordinary qualifications are nonmaterial limitations",
    )


class QuestionAssessment(StrictModel):
    requirement_id: str
    state: Literal["supported", "partial", "unresolved"]
    provisional_answer: str = Field(min_length=1, max_length=5000)
    supporting_evidence_ids: list[str] = Field(max_length=40)
    gaps: list[QuestionGap] = Field(max_length=20)
    followup_queries: list[SearchQuery] = Field(max_length=8)
    additional_research_justified: bool
    limitations: list[str] = Field(default_factory=list, max_length=20)
    disconfirmation_examined: bool = Field(
        default=False,
        description="The supplied retained originals were examined for contrary material, alternatives and qualifications; this never means an independent search was executed",
    )


class NarrativeStatement(StrictModel):
    """A paraphrase or explicitly labelled inference with persistent premises."""

    text: str = Field(min_length=1, max_length=12000)
    evidence_ids: list[str] = Field(min_length=1, max_length=200)
    classification: Literal["verified_fact", "supported_inference", "provisional", "contradictory"]
    qualifications: list[str] = Field(max_length=20)


class NarrativeSection(StrictModel):
    title: str = Field(min_length=1, max_length=200)
    requirement_ids: list[str] = Field(min_length=1, max_length=40)
    statements: list[NarrativeStatement] = Field(min_length=1, max_length=100)


class NarrativeTableRow(StrictModel):
    cells: list[str] = Field(min_length=1, max_length=8)
    evidence_ids: list[str] = Field(min_length=1, max_length=40)


class NarrativeTable(StrictModel):
    """A comparison table; every row cites the evidence its cells state."""

    title: str = Field(min_length=1, max_length=200)
    columns: list[str] = Field(min_length=2, max_length=8)
    rows: list[NarrativeTableRow] = Field(min_length=1, max_length=40)


class ResearchNarrative(StrictModel):
    # Advertise the strict item schema; validate returned items individually so
    # one malformed statement cannot destroy a parseable sibling on replay.
    sections: list[SkipValidation[NarrativeSection]] = Field(max_length=80)
    # A direct answer to the question, and comparison tables, when the request asks.
    answer: list[SkipValidation[NarrativeStatement]] = Field(default_factory=list, max_length=8)
    tables: list[SkipValidation[NarrativeTable]] = Field(default_factory=list, max_length=6)

    @field_serializer("sections", "answer", "tables")
    def serialized_items(self, items: list[Any]) -> list[Any]:
        return [i.model_dump() if isinstance(i, StrictModel) else i for i in items]


class FactualStatement(NarrativeStatement):
    """Persisted statement, including its application-bound premises."""

    claim_ids: list[str] = Field(min_length=1, max_length=100)
    evidence_ids: list[str] = Field(max_length=200)


class FactualSubject(StrictModel):
    title: str = Field(min_length=1, max_length=200)
    requirement_ids: list[str] = Field(min_length=1, max_length=40)
    statements: list[FactualStatement] = Field(min_length=1, max_length=100)


class SynthesisDisposition(StrictModel):
    claim_id: str
    status: Literal["included", "merged", "excluded", "deferred"]
    reason: str = Field(min_length=1, max_length=1000)
    represented_by_claim_ids: list[str] = Field(default_factory=list, max_length=100)


class GapReconciliation(StrictModel):
    requirement_id: str
    gap_key: str
    status: Literal["qualified_by_findings", "remains_unresolved"]
    text: str = Field(min_length=1, max_length=2000)
    claim_ids: list[str] = Field(min_length=1, max_length=100)
    evidence_ids: list[str] = Field(min_length=1, max_length=200)


class FactualSynthesisBatch(StrictModel):
    """Bounded subject synthesis; coverage sufficiency is a separate record."""

    sections: list[FactualSubject] = Field(max_length=80)
    dispositions: list[SynthesisDisposition] = Field(max_length=200)
    gap_reconciliations: list[GapReconciliation] = Field(default_factory=list, max_length=40)
