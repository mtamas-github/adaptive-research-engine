"""Search and candidate selection (plan §4.2 step 2).

- Required-language queries are generated in code, so discovery never depends on
  the planner proposing something (R09).
- A query is sent once per project: its identity is recorded with the dispatch.
- Candidates are taken round-robin across queries, so one query (or criterion)
  cannot fill every document slot (M03). Hits outside the policy are recorded
  as denials and never fetched. At equal rank, a publisher with fewer retained
  documents goes first.
- A round's queries are taken one criterion at a time: unanswered criteria
  first, then partial, then answered, and no criterion gets a second query
  before every open criterion has had one. Within a criterion a language not
  yet used this round is preferred, without a quota. A query restricted to a
  host the policy does not review (``site:``) is never sent.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from urllib.parse import urlsplit

from research_engine.pipeline.boundary import SearchHit
from research_engine.pipeline.brief import Brief
from research_engine.pipeline.caller import digest
from research_engine.pipeline.errors import ProviderError, ProviderUnavailable
from research_engine.pipeline.ledger import Bound, Kind
from research_engine.pipeline.outcome import CriterionStatus
from research_engine.pipeline.policy import UNREVIEWED, decide, policy_digest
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
    depth: int = 0  # links followed from a search hit or known URL to reach it
    via: Mapping[str, Any] | None = None  # how a followed link was found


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


async def unattempted(
    stage: Stage,
    queries: list[Query],
    states: Mapping[str, CriterionStatus] | None = None,
) -> list[Query]:
    """Queries not yet sent in this project, without duplicates, ordered across
    criteria (see the module notes) and capped per round."""
    sent = await stage.corpus.attempted_queries(stage.brief.project_id)
    fresh: dict[str, Query] = {}
    for query in queries:
        identity = query_identity(stage.brief, query)
        if identity not in sent and not _unreviewed_site(stage.brief, query):
            fresh.setdefault(identity, query)
    ordered = order_queries(stage.brief, list(fresh.values()), states or {})
    return ordered[: stage.brief.limits.queries_per_round]


PRIORITY = {CriterionStatus.UNANSWERED: 0, CriterionStatus.PARTIAL: 1, CriterionStatus.ANSWERED: 2}


def order_queries(
    brief: Brief, queries: list[Query], states: Mapping[str, CriterionStatus]
) -> list[Query]:
    """Round-robin over criteria, most open first; prefer an unused language."""
    position = {c.criterion_id: i for i, c in enumerate(brief.criteria)}

    def key(criterion_id: str) -> tuple[int, int]:
        status = states.get(criterion_id, CriterionStatus.UNANSWERED)
        return PRIORITY.get(status, 0), position.get(criterion_id, len(position))

    buckets: dict[tuple[int, int], list[Query]] = {}
    for query in queries:
        target = min(query.criterion_ids or ("",), key=key)
        buckets.setdefault(key(target), []).append(query)
    order = [buckets[k] for k in sorted(buckets)]
    used: Counter[str] = Counter()
    result: list[Query] = []
    while any(order):
        for bucket in order:
            if bucket:
                pick = min(bucket, key=lambda q: used[q.language])  # first wins ties
                bucket.remove(pick)
                used[pick.language] += 1
                result.append(pick)
    return result


def _unreviewed_site(brief: Brief, query: Query) -> bool:
    match = re.search(r"\bsite:(\S+)", query.text)
    if not match:
        return False
    reason = decide(brief.source_policy, "https://" + match.group(1)).reason
    return reason.endswith(UNREVIEWED) or reason.startswith("denied host")


async def known_candidates(stage: Stage) -> list[Candidate]:
    """Original URLs named in the brief, fetched without searching when not yet seen."""
    brief = stage.brief
    ids = tuple(c.criterion_id for c in brief.criteria)
    origin = Query(
        "known original URL", brief.required_languages[0] if brief.required_languages else "", ids
    )
    project = brief.project_id
    policy = policy_digest(brief.source_policy)
    seen = await stage.corpus.retained_urls(project) | set(
        await stage.corpus.denials(project, policy)
    )
    chosen: list[Candidate] = []
    for url in brief.known_urls:
        decision = decide(brief.source_policy, url)
        if decision.url in seen:
            continue
        seen.add(decision.url)
        if decision.permitted:
            chosen.append(Candidate(decision.url, "", origin))
        else:
            await stage.corpus.record_denial(stage.run, decision.url, decision.reason, policy)
    return chosen


async def search(stage: Stage, queries: list[Query], slots: int | None = None) -> list[Candidate]:
    """Run the queries and select up to ``slots`` candidates (default: the round's)."""
    results = [(query, await _search_one(stage, query)) for query in queries]
    limit = stage.brief.limits.documents_per_round if slots is None else slots
    return await _select(stage, results, limit)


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
    stage: Stage, results: list[tuple[Query, tuple[SearchHit, ...]]], slots: int
) -> list[Candidate]:
    project = stage.brief.project_id
    retained = await stage.corpus.retained_urls(project)
    policy = policy_digest(stage.brief.source_policy)
    seen = retained | set(await stage.corpus.denials(project, policy))
    per_host = Counter(_host(url) for url in retained)
    chosen: list[Candidate] = []
    depth = max((len(hits) for _, hits in results), default=0)
    for rank in range(depth):
        row = [(query, hits[rank]) for query, hits in results if rank < len(hits)]
        row.sort(key=lambda pair: per_host[_host(pair[1].url)])  # stable: query order kept
        for query, hit in row:
            if len(chosen) >= slots:
                break
            decision = decide(stage.brief.source_policy, hit.url)
            if decision.url in seen:
                continue
            seen.add(decision.url)
            if not decision.permitted:
                await stage.corpus.record_denial(stage.run, decision.url, decision.reason, policy)
                continue
            per_host[_host(decision.url)] += 1
            chosen.append(Candidate(decision.url, hit.title, query))
    return chosen


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").removeprefix("www.")
