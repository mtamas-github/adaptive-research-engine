"""Registry-bound acquisition contracts. Models never manufacture source URLs."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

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


class SearchPlan(StrictModel):
    queries: list[SearchQuery] = Field(max_length=100)
    known_original_urls: list[str] = Field(default_factory=list, max_length=100)
    languages: list[str] = Field(
        min_length=1,
        max_length=20,
        description="Include every exact code from trusted scope.languages, without translating codes to names",
    )
    jurisdictions: list[str] = Field(min_length=1, max_length=30)
    rationale: str


class SearchResult(StrictModel):
    url: str
    title: str = ""
    content: str = ""
    score: float | None = None


class SearchPage(StrictModel):
    results: list[SearchResult]
    request_id: str | None = None
    credits: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    cached_from_execution: str | None = None


class FetchReceipt(StrictModel):
    source_id: str | None = None
    document_id: str | None = None
    passage_ids: list[str] = Field(default_factory=list)
    status: Literal["retrieved", "rejected", "inaccessible"]
    reason: str = ""
    raw_content_hash: str | None = None
    limitations: list[str] = Field(default_factory=list)
    diagnostics: dict[str, Any] = Field(default_factory=dict)


class InvestigationInput(StrictModel):
    payload: dict[str, object]
