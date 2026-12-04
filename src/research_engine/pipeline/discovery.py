"""Search and candidate selection (plan §4.2 step 2).

- Required-language queries are generated in code, so discovery never depends on
  the planner proposing something (R09).
- A query is sent once per project: its identity is recorded with the dispatch.
- Candidates are taken round-robin across queries, so one query (or criterion)
  cannot fill every document slot (M03). Hits outside the policy are recorded
  as denials and never fetched.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from research_engine.pipeline.boundary import SearchHit
from research_engine.pipeline.brief import Brief
from research_engine.pipeline.caller import digest
from research_engine.pipeline.errors import ProviderError, ProviderUnavailable
from research_engine.pipeline.ledger import Bound, Kind
from research_engine.pipeline.policy import decide
from research_engine.pipeline.repository import Dispatch, Receipt, dispatch_key
from research_engine.pipeline.stage import Stage

SEARCH_CREDITS_BOUND = 2  # an advanced search costs at most two credits
# Credentials or account refused: no later search can succeed.
REFUSED = frozenset({401, 402, 403})


@dataclass(frozen=True)
class Query:
    text: str
    language: str
    criterion_ids: tuple[str, ...]


@dataclass(frozen=True)
class Candidate:
    url: str
    title: str
    query: Query


def query_identity(brief: Brief, query: Query) -> str:
    return digest(
        {
            "project": str(brief.project_id),
            "text": " ".join(query.text.lower().split()),
            "language": query.language,
            "jurisdiction": brief.jurisdiction,
        }
    )


def required_language_queries(brief: Brief) -> list[Query]:
    """One query per required language built from the question itself."""
    ids = tuple(c.criterion_id for c in brief.criteria)
    return [Query(brief.question, language, ids) for language in brief.required_languages]


async def unattempted(stage: Stage, queries: list[Query]) -> list[Query]:
    """Queries not yet sent in this project, without duplicates, capped per round."""
    sent = await stage.corpus.attempted_queries(stage.brief.project_id)
    fresh: dict[str, Query] = {}
    for query in queries:
        identity = query_identity(stage.brief, query)
        if identity not in sent:
            fresh.setdefault(identity, query)
    return list(fresh.values())[: stage.brief.limits.queries_per_round]


async def known_candidates(stage: Stage) -> list[Candidate]:
    """Original URLs named in the brief, fetched without searching when not yet seen."""
    brief = stage.brief
    ids = tuple(c.criterion_id for c in brief.criteria)
    origin = Query(
        "known original URL", brief.required_languages[0] if brief.required_languages else "", ids
    )
    project = brief.project_id
    seen = await stage.corpus.retained_urls(project) | set(await stage.corpus.denials(project))
    chosen: list[Candidate] = []
    for url in brief.known_urls:
        decision = decide(brief.source_policy, url)
        if decision.url in seen:
            continue
        seen.add(decision.url)
        if decision.permitted:
            chosen.append(Candidate(decision.url, "", origin))
        else:
            await stage.corpus.record_denial(stage.run, decision.url, decision.reason)
    return chosen


async def search(stage: Stage, queries: list[Query]) -> list[Candidate]:
    """Run the queries and select this round's candidates."""
    results = [(query, await _search_one(stage, query)) for query in queries]
    return await _select(stage, results)


async def _search_one(stage: Stage, query: Query) -> tuple[SearchHit, ...]:
    bound = Bound(usd=stage.search_usd_per_credit * SEARCH_CREDITS_BOUND, seconds=30)
    failure: ProviderError | None = None
    for _ in range(stage.search_retries + 1):
        stage.ledger.admit(Kind.SEARCH, bound)
        dispatch = Dispatch(
            key=dispatch_key(Kind.SEARCH),
            kind=Kind.SEARCH,
            agent="search",
            provider="search",
            bound=bound,
            identity=query_identity(stage.brief, query),
            meta={"query": query.text, "language": query.language},
        )
        await stage.repo.begin(stage.run, dispatch)
        try:
            page = await stage.search.search(
                query.text, language=query.language, jurisdiction=stage.brief.jurisdiction
            )
        except ProviderError as error:
            await _settle(stage, dispatch, None, "failed", str(error))
            if error.status in REFUSED:
                raise ProviderUnavailable(f"search: {error}") from error
            if not error.retryable:
                return ()  # this query was rejected; the other queries still run
            failure = error
            continue
        credits = None if page.credits is None else Decimal(str(page.credits))
        cost = None if credits is None else credits * stage.search_usd_per_credit
        await _settle(stage, dispatch, cost, "completed", None, hits=len(page.hits))
        return page.hits
    raise ProviderUnavailable(f"search: retries exhausted ({failure})") from failure


async def _settle(
    stage: Stage,
    dispatch: Dispatch,
    cost: Decimal | None,
    status: str,
    error: str | None,
    **details: int,
) -> None:
    recorded = stage.ledger.settle(dispatch.bound, cost)
    await stage.repo.settle(
        stage.run,
        dispatch,
        Receipt(
            status=status,
            cost=recorded,
            cost_known=cost is not None,
            active_seconds=stage.ledger.active_seconds,
            error=error,
            usable=status == "completed",
            details=dict(details),
        ),
    )


async def _select(
    stage: Stage, results: list[tuple[Query, tuple[SearchHit, ...]]]
) -> list[Candidate]:
    project = stage.brief.project_id
    seen = await stage.corpus.retained_urls(project) | set(await stage.corpus.denials(project))
    chosen: list[Candidate] = []
    depth = max((len(hits) for _, hits in results), default=0)
    for rank in range(depth):
        for query, hits in results:
            if rank >= len(hits) or len(chosen) >= stage.brief.limits.documents_per_round:
                continue
            decision = decide(stage.brief.source_policy, hits[rank].url)
            if decision.url in seen:
                continue
            seen.add(decision.url)
            if not decision.permitted:
                await stage.corpus.record_denial(stage.run, decision.url, decision.reason)
                continue
            chosen.append(Candidate(decision.url, hits[rank].title, query))
    return chosen
