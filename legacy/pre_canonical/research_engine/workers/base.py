from __future__ import annotations

from typing import Any, Literal, Protocol

from pydantic import Field

from research_engine.config import StrictModel


class RetrievedSource(StrictModel):
    url: str
    title: str = ""
    publisher: str | None = None
    published_at: str | None = None
    jurisdiction: str | None = None
    content: str | None = None
    retrieval_status: str = "pending"
    preservation_permitted: bool = False


class ResearchRequest(StrictModel):
    task_id: str
    query: str
    depth: int = 0
    documents: list[str] = Field(default_factory=list)
    brief: dict[str, Any] = Field(default_factory=dict)
    research_depth: int | None = None
    research_breadth: int | None = None
    remaining_seconds: float | None = Field(default=None, ge=0)
    budget_usd: float | None = Field(default=None, gt=0)


class WorkerResult(StrictModel):
    report: str
    status: Literal["completed", "partial", "failed"] = "completed"
    narrative_classification: Literal["unverified"] = "unverified"
    diagnostics: dict[str, Any] = Field(default_factory=dict)
    context: list[Any] = Field(default_factory=list)
    sources: list[RetrievedSource] = Field(default_factory=list)
    estimated_cost: float | None = Field(default=None, ge=0)
    actual_cost: float | None = Field(default=None, ge=0)
    reported_cost: float | None = Field(default=None, ge=0)
    usage: dict[str, Any] = Field(default_factory=dict)
    provider: str = "gpt-researcher"
    model: str | None = None


class ResearchWorker(Protocol):
    async def research(self, request: ResearchRequest) -> WorkerResult: ...
