"""Persisted source and investigation results shared by the canonical workflow."""

from typing import Any, Literal

from pydantic import Field

from research_engine.config_base import StrictModel


class RetrievedSource(StrictModel):
    url: str
    title: str = ""
    publisher: str | None = None
    published_at: str | None = None
    jurisdiction: str | None = None
    content: str | None = None
    retrieval_status: str = "pending"
    preservation_permitted: bool = False


class ResearchResult(StrictModel):
    report: str
    status: Literal["completed", "partial", "failed"] = "completed"
    diagnostics: dict[str, Any] = Field(default_factory=dict)
    usage: dict[str, Any] = Field(default_factory=dict)
    provider: str = "evidence-first"
    model: str | None = None
    estimated_cost: float | None = Field(default=None, ge=0)
    actual_cost: float | None = Field(default=None, ge=0)
    reported_cost: float | None = Field(default=None, ge=0)
