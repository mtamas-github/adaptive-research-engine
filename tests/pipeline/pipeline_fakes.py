"""Boundary fakes for the pipeline: model, search and fetch only.

Scenarios script behaviour through role handlers and a fake web. Reply builders
hide the response schemas, so a schema change in phase 3 touches only this file.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel

from research_engine.pipeline.boundary import (
    FetchedPage,
    ModelReply,
    Role,
    SearchHit,
    SearchPage,
)
from research_engine.pipeline.errors import ProviderError
from research_engine.pipeline.schemas import (
    CriterionAssessment,
    ExtractionChoices,
    GapReport,
    PlannedQuery,
    ResearchNarrative,
    ResearchPlan,
    RoundAssessment,
    VerificationChoices,
)

Request = dict[str, Any]
Handler = Callable[[Request], "str | BaseModel | BaseException"]


class SimulatedCrash(BaseException):
    """Process death. BaseException so no pipeline handler can swallow it."""


# --------------------------------------------------------------------------- model


@dataclass
class ScriptedModel:
    """Answers by role. A list of handlers is consumed in order; the last repeats."""

    handlers: dict[Role, Handler | list[Handler]]
    input_tokens: int | None = 1_000
    output_tokens: int | None = 200
    # Per-role token usage per call, consumed in order; the last entry repeats.
    tokens_by_role: dict[Role, list[tuple[int | None, int | None]]] = field(default_factory=dict)
    crash_on: tuple[Role, int] | None = None
    calls: list[tuple[Role, Request]] = field(default_factory=list)

    def count(self, role: Role) -> int:
        return sum(r == role for r, _ in self.calls)

    async def complete(
        self, role: Role, request: Request, schema: type[BaseModel], *, instructions: str = ""
    ) -> ModelReply:
        self.calls.append((role, json.loads(json.dumps(request, default=str))))
        if self.crash_on and self.crash_on == (role, self.count(role)):
            raise SimulatedCrash(f"crash during {role} call {self.count(role)}")
        script = self.handlers.get(role)
        if script is None:
            raise AssertionError(f"Unexpected model role {role}")
        if isinstance(script, list):
            handler = script[min(self.count(role) - 1, len(script) - 1)]
        else:
            handler = script
        result = handler(request)
        if isinstance(result, BaseException):
            raise result
        text = result.model_dump_json() if isinstance(result, BaseModel) else result
        usage = self.tokens_by_role.get(role)
        tokens = (
            usage[min(self.count(role) - 1, len(usage) - 1)]
            if usage
            else (self.input_tokens, self.output_tokens)
        )
        return ModelReply(text=text, input_tokens=tokens[0], output_tokens=tokens[1])


# --------------------------------------------------------------------------- web


@dataclass
class Page:
    body: str
    content_type: str = "text/html"
    redirect_to: str | None = None
    status: int = 200
    encoding: str = "utf-8"  # the bytes served; declare it (or not) in content_type or <meta>


@dataclass
class FakeWeb:
    """A tiny web: pages by URL; search results by query term, else by language."""

    pages: dict[str, Page] = field(default_factory=dict)
    results_by_language: dict[str, list[str]] = field(default_factory=dict)
    results_by_term: dict[str, list[str]] = field(default_factory=dict)
    search_errors: list[ProviderError] = field(default_factory=list)  # consumed in order
    search_always_fails: ProviderError | None = None
    searches: list[tuple[str, str]] = field(default_factory=list)
    fetches: list[str] = field(default_factory=list)

    def languages_searched(self) -> set[str]:
        return {language for _, language in self.searches}

    async def search(self, query: str, *, language: str, jurisdiction: str | None) -> SearchPage:
        self.searches.append((query, language))
        if self.search_always_fails:
            raise self.search_always_fails
        if self.search_errors:
            raise self.search_errors.pop(0)
        by_term = [
            url
            for term, urls in self.results_by_term.items()
            if term.lower() in query.lower()
            for url in urls
        ]
        urls = by_term or self.results_by_language.get(language, [])
        hits = tuple(
            SearchHit(url=url, title=f"Result {i}", snippet=self.pages[url].body[:120])
            for i, url in enumerate(urls)
            if url in self.pages
        )
        return SearchPage(hits=hits, credits=1.0)

    async def fetch(self, url: str) -> FetchedPage:
        self.fetches.append(url)
        chain = [url]
        page = self.pages.get(url)
        while page is not None and page.redirect_to:
            chain.append(page.redirect_to)
            page = self.pages.get(page.redirect_to)
        if page is None:
            return FetchedPage(url, chain[-1], tuple(chain), 404, "text/plain", b"")
        return FetchedPage(
            url,
            chain[-1],
            tuple(chain),
            page.status,
            page.content_type,
            page.body.encode(page.encoding),
        )


def html(title: str, *paragraphs: str) -> Page:
    body = "".join(f"<p>{p}</p>" for p in paragraphs)
    return Page(f"<html><head><title>{title}</title></head><body>{body}</body></html>")


def host(url: str) -> str:
    return urlsplit(url).hostname or ""


# --------------------------------------------------------------------------- builders


def _criteria(request: Request) -> list[str]:
    return [c["id"] for c in request.get("criteria", [])]


def _labels(request: Request, kind: str) -> list[str]:
    return [label for label, k in request.get("refs", {}).items() if k == kind]


def plan_gaps(request: Request) -> list[str]:
    """The gap labels the planner must address now."""
    return [g["ref"] for g in request.get("gaps", []) if g.get("plan_now")]


def plan_nothing() -> Handler:
    """The R09 behaviour: the model declines to propose any query."""
    return lambda request: ResearchPlan()


def plan_queries(*queries: tuple[str, str]) -> Handler:
    """Fixed queries as (text, language), each covering every criterion researched
    here and every gap to plan now."""

    def handler(request: Request) -> BaseModel:
        ids = request.get("researched_here") or _criteria(request)
        refs = plan_gaps(request) or [g["ref"] for g in request.get("gaps", [])]
        return ResearchPlan(
            queries=[
                PlannedQuery(text=t, language=lang, criterion_ids=ids, gap_refs=refs)
                for t, lang in queries
            ]
        )

    return handler


def plan_or_dispose(*queries: tuple[str, str]) -> Handler:
    """The queries on the first planning; afterwards every gap is disposed of as
    having no further approach (a planner that knows nothing more to try)."""
    first = plan_queries(*queries)
    seen: list[int] = []

    def handler(request: Request) -> BaseModel:
        seen.append(1)
        if len(seen) == 1:
            return first(request)
        return ResearchPlan(
            dispositions=[
                {"gap_ref": ref, "kind": "no_further_approach", "reason": "Fixture"}
                for ref in plan_gaps(request)
            ]
        )

    return handler


def criteria_by_marker(text: str, criterion_ids: list[str]) -> list[str]:
    """Criteria whose ``[id]`` marker appears in the passage text; all if none do."""
    marked = [i for i in criterion_ids if f"[{i}]" in text]
    return marked or criterion_ids


def extract_each_passage(stance: str = "supporting") -> Handler:
    """One claim per supplied passage, citing it, for the criteria marked in its text."""

    def handler(request: Request) -> BaseModel:
        ids = _criteria(request)
        passages = [p for p in request.get("passages", []) if p["text"].strip()]
        return ExtractionChoices.model_validate(
            {
                "claims": [
                    {
                        "text": f"Claim: {p['text'][:200]}",
                        "kind": "direct",
                        "requirement_ids": criteria_by_marker(p["text"], ids),
                        "applicable_jurisdictions": [],
                        "legal_origin": None,
                        "time_period": None,
                        "units": None,
                        "denominator": None,
                        "references": [{"passage_id": p["ref"], "stance": stance}],
                    }
                    for p in passages
                ],
                "passages": [
                    {
                        "passage_id": p["ref"],
                        "languages": ["en"],
                        "material": True,
                        "status": "complete",
                        "rationale": "Fixture",
                    }
                    for p in request.get("passages", [])
                ],
                "overflow": False,
                "unresolved_questions": [],
            }
        )

    return handler


def verify_all(supported: bool = True) -> Handler:
    def handler(request: Request) -> BaseModel:
        return VerificationChoices.model_validate(
            {
                "verdicts": [
                    {
                        "supported": supported,
                        "jurisdiction_matches": True,
                        "scope_matches": True,
                        "time_matches": True,
                        "original_source": True,
                        "rationale": "Fixture verdict",
                        "evidence_id": link["ref"],
                        "applicable_jurisdictions": [],
                    }
                    for link in request.get("links", [])
                ]
            }
        )

    return handler


def assess_from_evidence(omit: Iterable[str] = ()) -> Handler:
    """Answered where supporting evidence exists for the criterion, else unanswered
    with one gap that continues the criterion's first open gap.

    ``omit`` leaves those criteria out of every response (a model ignoring them).
    """
    omitted = set(omit)

    def handler(request: Request) -> BaseModel:
        rows = []
        for criterion_id in _criteria(request):
            if criterion_id in omitted:
                continue
            refs = [
                e["ref"]
                for e in request.get("evidence", [])
                if criterion_id in e.get("criterion_ids", []) and e.get("stance") == "supporting"
            ]
            rows.append(
                CriterionAssessment(
                    criterion_id=criterion_id,
                    state="answered" if refs else "unanswered",
                    answer="Supported by fixture evidence" if refs else "No evidence yet",
                    evidence_refs=refs,
                    gaps=[]
                    if refs
                    else [
                        GapReport(
                            text="No supporting evidence", continues=open_gap(request, criterion_id)
                        )
                    ],
                )
            )
        return RoundAssessment(criteria=rows)

    return handler


def gap_refs(request: Request, criterion_id: str, now: bool = True) -> list[str]:
    """A planner request's gap labels for one criterion (only those to plan now)."""
    return [
        g["ref"]
        for g in request.get("gaps", [])
        if g["criterion_id"] == criterion_id and (g.get("plan_now") or not now)
    ]


def open_gap(request: Request, criterion_id: str) -> str | None:
    """An assessor request's first open gap label for one criterion."""
    for criterion in request.get("criteria", []):
        if criterion["id"] == criterion_id and criterion.get("open_gaps"):
            return str(criterion["open_gaps"][0]["ref"])
    return None


def write_per_evidence(classification: str = "verified_fact", invalid: int = 0) -> Handler:
    """One statement per supplied evidence item; the first ``invalid`` cite an unknown ref."""

    def handler(request: Request) -> BaseModel:
        evidence = request.get("evidence", [])
        statements = [
            {
                "text": f"Finding {i}: {e['claim'][:200]}",
                "evidence_ids": ["E999"] if i < invalid else [e["ref"]],
                "classification": classification,
                "qualifications": [],
            }
            for i, e in enumerate(evidence)
        ]
        sections = (
            [{"title": "Findings", "requirement_ids": _criteria(request), "statements": statements}]
            if statements
            else []
        )
        return ResearchNarrative.model_validate({"sections": sections})

    return handler


def invalid_json() -> Handler:
    return lambda request: "{not json"


def http_error(status: int) -> Handler:
    return lambda request: ProviderError(
        f"HTTP {status}", retryable=status in {429, 503}, status=status
    )


def calls_by_role(model: ScriptedModel) -> dict[str, int]:
    counts: dict[str, int] = defaultdict(int)
    for role, _ in model.calls:
        counts[role] += 1
    return dict(counts)
