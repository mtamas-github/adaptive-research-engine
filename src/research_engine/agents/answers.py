"""Evidence-labelled report contracts for the writer."""

from typing import Any, Literal

from pydantic import Field, SkipValidation, field_serializer

from research_engine.config_base import StrictModel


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
