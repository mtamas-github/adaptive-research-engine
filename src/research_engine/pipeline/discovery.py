"""Search and candidate selection (plan §4.2 step 2).

- Required-language queries are generated in code, so discovery never depends on
  the planner proposing something (R09).
- A query is sent once per project: its identity is recorded with the dispatch.
- Candidates are taken round-robin across queries, so one query (or criterion)
  cannot fill every document slot (M03). Hits outside the policy are recorded
  as denials and never fetched. At equal rank, a publisher with fewer retained
  documents goes first.
- A round's queries are chosen one at a time for the most open criterion: no
  criterion gets a second query before every criterion with a proposal has had
  one; among those, unanswered before partial before answered, then the criterion
  with the fewest searches so far in the project (searches carry their criterion
  ids; a query serving several criteria counts for each and is placed by its most
  open one, not its lowest-numbered). So when a round has fewer slots than open
  criteria, the slots rotate to the least-searched criteria across rounds, while
  the research plan's queued searches (``pipeline.work``) decide what is needed. Within a tie a language not yet used this round is preferred. A query restricted to a host the policy does not
  review (``site:``) is never sent, nor one for a site cooling in this run
  (``pipeline.outcomes``), and a round sends at most one ``site:`` search per site,
  so rewordings of one restricted search are not sent together.
- What each search's hits became (already known, refused, chosen) is recorded as
  ``search_outcome``, and a retained document records the search that found it.
  Within a run a URL that failed for good is not chosen again. Hits on a cooling
  site go after the others. With the open-web default, no site takes more than half
  of one selection's document slots (its other hits stay available to later
  rounds), so one search cannot spend every slot on a single site; an allowlist
  project keeps the earlier behaviour.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any
from urllib.parse import urlsplit

from research_engine.pipeline.approaches import approach, ended, keys_of, record_keys, sites_ended
from research_engine.pipeline.approaches import states as approach_states
from research_engine.pipeline.boundary import SearchHit
from research_engine.pipeline.brief import Brief
from research_engine.pipeline.caller import digest
from research_engine.pipeline.corpus import criterion_key
from research_engine.pipeline.errors import ProviderError, ProviderUnavailable
from research_engine.pipeline.ledger import Bound, Kind
from research_engine.pipeline.outcome import CriterionStatus
from research_engine.pipeline.outcomes import (
    History,
    cooling,
    failed_urls,
    load,
    site_of,
    unreachable,
)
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
    gap_ids: tuple[str, ...] = ()  # the research plan's gaps it serves (``pipeline.work``)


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


def _spent(stage: Stage, history: History) -> Counter[str]:
    """Searches already made per criterion. An isolated run counts by criterion key,
    because criterion ids repeat across briefs; other runs count by id, as before."""
    if stage.scope_keys is None:
        return Counter(c for s in history.searches for c in s.criterion_ids)
    by_key = {criterion_key(c): c.criterion_id for c in stage.brief.criteria}
    return Counter(
        by_key[k] for s in history.searches for k in record_keys(stage.brief, s) if k in by_key
    )


async def carried_held(stage: Stage, queries: list[Query]) -> list[Query]:
    """Of the queries carried from an earlier execution's plan, those held back: their
    approach, or the site of its ``site:`` searches, was cooling or exhausted right
    after it was last tried (``approaches.ended``, ``approaches.sites_ended``). Their
    gaps are planned again with that history in view; an unproductive approach is
    not resumed on an earlier plan's word alone."""
    history = await load(stage.corpus.db, stage.brief.project_id)
    verdicts = ended(history, stage.brief, stage.run.run_id)
    cooled = sites_ended(history, stage.run.run_id)
    held = []
    for query in queries:
        keys = keys_of(stage.brief, query.criterion_ids)
        key = approach(query.gap_ids, keys, query.text, query.language)
        if verdicts.get(key) in {"cooling", "exhausted"} or site_of(query.text) in cooled:
            held.append(query)
    return held


async def unattempted(
    stage: Stage,
    queries: list[Query],
    states: Mapping[str, CriterionStatus] | None = None,
    values: Mapping[str, str] | None = None,
    *,
    cap: bool = True,
) -> list[Query]:
    """Queries not yet sent in this project, without duplicates, ordered across
    criteria (see the module notes). Queries of a cooling or exhausted approach
    (``pipeline.approaches``) are held back, as are queries serving only criteria
    with no further search value. With ``cap``, at most one query per approach and
    one ``site:`` query per site are chosen, up to the round's query limit; without
    it, every runnable query is returned (the plan's queue)."""
    sent = await stage.corpus.attempted_queries(stage.brief.project_id)
    history = await load(stage.corpus.db, stage.brief.project_id)
    cool = cooling(history, stage.run.run_id)
    held = approach_states(history, stage.brief, stage.run.run_id)
    values = values or {}
    spent = _spent(stage, history)
    fresh: dict[str, Query] = {}
    approach_of: dict[str, str] = {}
    for query in queries:
        identity = query_identity(stage.brief, query)
        site = site_of(query.text)
        if identity in sent or _unreviewed_site(stage.brief, query) or (site and site in cool):
            continue
        if query.criterion_ids and all(values.get(c) == "none" for c in query.criterion_ids):
            continue  # every criterion it serves has no further search value
        keys = keys_of(stage.brief, query.criterion_ids)
        key = approach(query.gap_ids, keys, query.text, query.language)
        if held.get(key) in {"cooling", "exhausted"}:
            continue
        approach_of[identity] = key
        fresh.setdefault(identity, query)
    ordered = order_queries(stage.brief, list(fresh.values()), states or {}, spent, values)
    if not cap:
        return ordered
    sites: set[str] = set()
    taken: set[str] = set()
    chosen: list[Query] = []
    for query in ordered:  # one site-restricted search per site, one search per approach
        site = site_of(query.text)
        key = approach_of[query_identity(stage.brief, query)]
        if (site and site in sites) or key in taken:
            continue
        sites.add(site or "")
        taken.add(key)
        chosen.append(query)
    return chosen[: stage.brief.limits.queries_per_round]


VALUE_RANK = {"high": 0, "low": 1, "none": 2}  # further search value, from the assessor
PRIORITY = {CriterionStatus.UNANSWERED: 0, CriterionStatus.PARTIAL: 1, CriterionStatus.ANSWERED: 2}


def order_queries(
    brief: Brief,
    queries: list[Query],
    states: Mapping[str, CriterionStatus],
    spent: Mapping[str, int] | None = None,
    values: Mapping[str, str] | None = None,
) -> list[Query]:
    """One query at a time for the most open criterion: fewest picks so far in this
    ordering, then state, then searches spent in the project, then position. A pick
    counts for every criterion it serves; prefer an unused language."""
    position = {c.criterion_id: i for i, c in enumerate(brief.criteria)}
    picked: Counter[str] = Counter()
    used_by: Counter[str] = Counter(spent or {})

    def need(criterion_id: str) -> tuple[int, int, int, int, int]:
        status = states.get(criterion_id, CriterionStatus.UNANSWERED)
        return (
            VALUE_RANK.get((values or {}).get(criterion_id, "high"), 0),
            picked[criterion_id],
            PRIORITY.get(status, 0),
            used_by[criterion_id],
            position.get(criterion_id, len(position)),
        )

    remaining = list(queries)
    languages: Counter[str] = Counter()
    result: list[Query] = []
    while remaining:
        # min() keeps the first of equals, so the proposer's order breaks ties.
        pick = min(
            remaining,
            key=lambda q: (min(map(need, q.criterion_ids or ("",))), languages[q.language]),
        )
        remaining.remove(pick)
        languages[pick.language] += 1
        picked.update(pick.criterion_ids)
        used_by.update(pick.criterion_ids)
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
    history = await load(stage.corpus.db, project)
    seen = (
        await stage.corpus.retained_urls(project)
        | set(await stage.corpus.denials(project, policy))
        | failed_urls(history, stage.run.run_id)
    )
    chosen: list[Candidate] = []
    stored = await stage.corpus.retained_urls(project)
    await stage.corpus.make_eligible(
        stage.run,
        brief,
        [
            decide(brief.source_policy, u).url
            for u in brief.known_urls
            if decide(brief.source_policy, u).url in stored
        ],
        "known",
    )
    for url in brief.known_urls:
        decision = decide(brief.source_policy, url)
        if decision.url in seen:
            continue
        seen.add(decision.url)
        if decision.permitted:
            chosen.append(Candidate(decision.url, "", origin, via={"kind": "known"}))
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
            meta={
                "query": query.text,
                "language": query.language,
                "criterion_ids": list(query.criterion_ids),
                "criterion_keys": sorted(keys_of(stage.brief, query.criterion_ids)),
                **({"gap_ids": list(query.gap_ids)} if query.gap_ids else {}),
            },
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
    history = await load(stage.corpus.db, project)
    known = retained | set(await stage.corpus.denials(project, policy))
    # Exact URLs whose last fetch failed permanently (any run) are not chosen again.
    blocked = failed_urls(history, stage.run.run_id) | set(unreachable(history))
    picker = _Picker(stage, known, known | blocked, slots)
    picker.per_host.update(_host(url) for url in retained)
    cool = cooling(history, stage.run.run_id)
    # Hits on cooling sites wait for slots the others leave. No site takes more than
    # half the slots in one selection; its further hits stay for a later round.
    # That share applies only with the open-web default: an allowlist names few publishers, so its hits
    # legitimately come from one or two sites.
    late: list[tuple[Query, SearchHit]] = []
    share = max(1, slots // 2) if stage.brief.source_policy.default is not None else slots
    depth = max((len(hits) for _, hits in results), default=0)
    for rank in range(depth):
        row = [(query, hits[rank]) for query, hits in results if rank < len(hits)]
        row.sort(key=lambda pair: picker.per_host[_host(pair[1].url)])  # stable sort
        for query, hit in row:
            if picker.taken[_host(hit.url)] >= share:
                continue
            if _host(hit.url) in cool:
                late.append((query, hit))
            else:
                await picker.consider(query, hit)
    for query, hit in late:
        if picker.taken[_host(hit.url)] < share:
            await picker.consider(query, hit)
    # A follow-up's search reaching a stored document makes it eligible, unfetched.
    await stage.corpus.make_eligible(stage.run, stage.brief, picker.reached & retained, "search")
    for query, _ in results:
        outcome = picker.tally.get(query, {"known": 0, "denied": 0, "selected": []})
        await stage.corpus.record_event(
            stage.run,
            "search_outcome",
            {"identity": query_identity(stage.brief, query), "query": query.text, **outcome},
        )
    return picker.chosen


@dataclass
class _Picker:
    """Chooses candidates in the order offered and tallies what each search's hits
    became: already known, refused, or chosen."""

    stage: Stage
    known: set[str]
    seen: set[str]
    slots: int
    chosen: list[Candidate] = field(default_factory=list)
    per_host: Counter[str] = field(default_factory=Counter)
    taken: Counter[str] = field(default_factory=Counter)  # chosen in this selection
    tally: dict[Query, dict[str, Any]] = field(default_factory=dict)
    reached: set[str] = field(default_factory=set)  # already-known URLs among the hits

    async def consider(self, query: Query, hit: SearchHit) -> None:
        stage = self.stage
        counts = self.tally.setdefault(query, {"known": 0, "denied": 0, "selected": []})
        decision = decide(stage.brief.source_policy, hit.url)
        if decision.url in self.known:
            counts["known"] += 1
            self.reached.add(decision.url)
        if len(self.chosen) >= self.slots or decision.url in self.seen:
            return
        self.seen.add(decision.url)
        if not decision.permitted:
            policy = policy_digest(stage.brief.source_policy)
            await stage.corpus.record_denial(stage.run, decision.url, decision.reason, policy)
            counts["denied"] += 1
            return
        self.per_host[_host(decision.url)] += 1
        self.taken[_host(decision.url)] += 1
        counts["selected"].append(decision.url)
        via = {"kind": "search", "search": query_identity(stage.brief, query)}
        self.chosen.append(Candidate(decision.url, hit.title, query, via=via))


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").removeprefix("www.")
