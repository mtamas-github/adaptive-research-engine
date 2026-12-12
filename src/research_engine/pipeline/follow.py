"""Following recorded links, within the existing round (design: link-following-design.md).

Discovery records (``document_links``) never change. Execution state
(``link_states``) is keyed by the frozen source policy, so an offer, selection,
denial or failure under one policy never suppresses a link under another.

- Offer: in full mode the planner is offered up to ``OFFER_COUNT`` unread links,
  chosen in code, from documents relevant to the criteria with open gaps: retrieved
  in this run, holding verified evidence for those criteria, found by a search for
  them, or reached by a link selected for them. Links in other documents of the
  project (earlier investigations, unrelated criteria) are not offered, and queued
  links are offered again only when they were selected for those criteria. A link
  is left out when its URL is already retained (or known to resolve to a retained
  document), already
  selected, fetched or denied under this policy, deeper than ``max_link_depth``, in
  a format the engine cannot read, or not permitted by the policy. Order: documents
  round-robin (shallowest, then newest first), so a listing or index is offered as
  readily as a page that yielded evidence; within a document, two body links then
  one navigation link, so navigation is a signal, not an exclusion; links offered
  before and not chosen go after those never offered, so offers rotate.
- When several records name the same URL (a listing's icon link and name link,
  or the same link on several pages), the offer shows the most informative one:
  non-empty anchor text first, then the longer context. All records are kept.
- A directory listing's own column-sorting controls (a link back to the listing's
  path whose query only sets the sort column and order, ``?C=N;O=D``) are not
  offered. Other query URLs, including pagination of the same path, are.
- Selection: the planner picks links in the same call that plans searches, each
  for the research plan's gaps it serves (``pipeline.plan``). A selected link stays actionable work until it is
  fetched, denied, or has failed permanently or ``MAX_ATTEMPTS`` times.
- Priority: each selection records ``[assessment, rank]`` in the state's provenance,
  where ``assessment`` counts the plannings that chose links and ``rank`` is the
  planner's own order. Queued links are offered again first, marked ``queued``;
  choosing one again moves it to the newest planning's order. Pending links are
  fetched newest planning first, then in the planner's order; never by URL.
- Release: a selected link whose every gap is exhausted (``work.limit_reached``)
  goes back to offered, so it is no longer fetched as queued work.
- Following: selected links are fetched through ``retain, with every existing
  permission check and ceiling. Recoverable failures are retried in later rounds.
  A queued link whose URL was retained through another path (search, a known URL)
  is settled as fetched and no longer counted as work left.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from research_engine.db.models import AcquisitionDocument, DocumentLink, LinkState, Source
from research_engine.pipeline.approaches import record_keys
from research_engine.pipeline.brief import Criterion, Mode
from research_engine.pipeline.corpus import criterion_key
from research_engine.pipeline.discovery import Candidate, Query
from research_engine.pipeline.links import unreadable
from research_engine.pipeline.outcomes import History, cooling, host_of, load
from research_engine.pipeline.policy import decide, policy_digest
from research_engine.pipeline.retain import RetainSummary
from research_engine.pipeline.stage import Stage

OFFER_COUNT = 40
OFFER_TEXT = 300
MAX_ATTEMPTS = 3
DONE = frozenset({"selected", "fetched", "denied", "failed"})


@dataclass(frozen=True)
class Offer:
    url: str
    text: str
    heading: str | None
    context: str
    linked_from: str
    navigation: bool
    depth: int
    referrers: int
    queued: bool = False
    fresh: bool = False  # never offered before under this policy

    def wire(self, ref: str) -> dict[str, Any]:
        value: dict[str, Any] = {
            "ref": ref,
            "url": self.url,
            "text": self.text,
            "context": self.context[:OFFER_TEXT],
            "linked_from": self.linked_from,
            "depth": self.depth,
        }
        if self.heading:
            value["heading"] = self.heading
        if self.navigation:
            value["in_navigation"] = True
        if self.referrers > 1:
            value["linking_documents"] = self.referrers
        if self.queued:
            value["queued"] = True
        return value


@dataclass(frozen=True)
class _Row:
    link: DocumentLink
    retrieved_at: datetime
    title: str
    host: str
    document_url: str = ""


def _policy(stage: Stage) -> str:
    return policy_digest(stage.brief.source_policy)


async def _rows(session: AsyncSession, project_id: uuid.UUID) -> list[_Row]:
    result = await session.execute(
        select(DocumentLink, AcquisitionDocument.retrieved_at, Source.title, Source.canonical_url)
        .join(AcquisitionDocument, AcquisitionDocument.id == DocumentLink.acquisition_document_id)
        .join(Source, Source.id == DocumentLink.source_id)
        .where(
            DocumentLink.project_id == project_id,
            ~AcquisitionDocument.provenance.has_key("quarantined"),
        )
    )
    return [
        _Row(link, retrieved, title or "", urlsplit(url).hostname or "", url)
        for link, retrieved, title, url in result.all()
    ]


async def _states(
    session: AsyncSession, project_id: uuid.UUID, policy: str
) -> dict[str, LinkState]:
    rows = await session.scalars(
        select(LinkState).where(LinkState.project_id == project_id, LinkState.policy_hash == policy)
    )
    return {row.url: row for row in rows}


def priority(state: LinkState) -> tuple[int, int, datetime, str]:
    """Fetch order: newest choosing planning first, then the planner's own order.
    States from before priorities were recorded keep their selection order."""
    seq, rank = (state.provenance or {}).get("priority", (0, 0))
    return (-int(seq), int(rank), state.created_at, str(state.id))


def actionable(state: LinkState) -> bool:
    return state.status == "selected" or (
        state.status == "failed" and state.attempts < MAX_ATTEMPTS
    )


SORT_COLUMN = re.compile(r"[NMSD](;O=[AD])?")


def sorting_control(document_url: str, url: str) -> bool:
    """A listing's sort link: same path as the listing, query only C (column) and
    O (order) with the server-index values, e.g. ``?C=N;O=D`` or ``?C=M&O=A``."""
    doc, link = urlsplit(document_url), urlsplit(url)
    if (doc.hostname, doc.path) != (link.hostname, link.path) or not link.query:
        return False
    pairs = parse_qsl(link.query, keep_blank_values=True)
    values = dict(pairs)
    if not pairs or set(values) - {"C", "O"} or len(values) != len(pairs) or "C" not in values:
        return False
    if "O" in values:
        return bool(re.fullmatch(r"[NMSD]", values["C"]) and re.fullmatch(r"[AD]", values["O"]))
    return bool(SORT_COLUMN.fullmatch(values["C"]))


def informative(rows: list[_Row]) -> _Row:
    """The record to show for one URL: non-empty anchor text, then longer context."""
    return min(
        rows,
        key=lambda r: (not r.link.anchor_text.strip(), -len(r.link.context), r.link.depth),
    )


def interleave(links: list[DocumentLink]) -> list[DocumentLink]:
    """Two body links, then one navigation link, in document order."""
    body = [link for link in links if not link.navigation]
    navigation = [link for link in links if link.navigation]
    result: list[DocumentLink] = []
    while body or navigation:
        result.extend(body[:2])
        del body[:2]
        if navigation:
            result.append(navigation.pop(0))
    return result


async def offers(
    stage: Stage, count: int = OFFER_COUNT, criteria: Collection[str] | None = None
) -> list[Offer]:
    """The unread links to offer the planner (see the module notes); ``criteria``:
    the ids of the criteria with open gaps (default: all of the brief's)."""
    brief = stage.brief
    if brief.mode is not Mode.FULL:
        return []
    async with stage.corpus.db.transaction() as session:
        rows = await _rows(session, brief.project_id)
        states = await _states(session, brief.project_id, _policy(stage))
    retained = await stage.corpus.retained_urls(brief.project_id)
    chosen = [c for c in brief.criteria if criteria is None or c.criterion_id in criteria]
    serves = {c.criterion_id for c in chosen} | {criterion_key(c) for c in chosen}
    history = await load(stage.corpus.db, brief.project_id)
    relevant = _relevant(stage, history, states, chosen)
    usable: list[_Row] = []
    queued: list[_Row] = []
    for row in rows:
        url = row.link.url
        state = states.get(url)
        if url in retained:
            continue
        if state is not None and actionable(state):
            if set(state.criterion_ids or ()) & serves:
                queued.append(row)
            continue
        if row.link.acquisition_document_id not in relevant:
            continue
        if state is not None and state.status in DONE:
            continue
        if row.link.depth > brief.limits.max_link_depth or unreadable(url):
            continue
        if sorting_control(row.document_url, url):
            continue
        if not decide(brief.source_policy, url).permitted:
            continue
        usable.append(row)
    by_document: dict[uuid.UUID, list[_Row]] = {}
    for row in usable:
        by_document.setdefault(row.link.acquisition_document_id, []).append(row)
    documents = sorted(
        by_document.values(),
        key=lambda rs: (rs[0].link.depth, -rs[0].retrieved_at.timestamp(), str(rs[0].link.id)),
    )
    queues = []
    for document_rows in documents:
        info = {r.link.id: r for r in document_rows}
        ordered = interleave(sorted((r.link for r in document_rows), key=lambda x: x.ordinal))
        queues.append([info[link.id] for link in ordered])
    referrers: dict[str, set[uuid.UUID]] = {}
    records: dict[str, list[_Row]] = {}
    for row in usable:
        referrers.setdefault(row.link.url, set()).add(row.link.acquisition_document_id)
        records.setdefault(row.link.url, []).append(row)
    sequence: list[_Row] = []
    taken: set[str] = set()
    for rank in range(max((len(q) for q in queues), default=0)):
        for queue in queues:
            if rank < len(queue) and queue[rank].link.url not in taken:
                taken.add(queue[rank].link.url)
                sequence.append(queue[rank])
    sequence.sort(key=lambda r: states[r.link.url].offers if r.link.url in states else 0)
    waiting: dict[str, list[_Row]] = {}
    for row in queued:
        waiting.setdefault(row.link.url, []).append(row)
        referrers.setdefault(row.link.url, set()).add(row.link.acquisition_document_id)
    records.update(waiting)
    first = [
        rs[0] for rs in sorted(waiting.values(), key=lambda rs: priority(states[rs[0].link.url]))
    ]
    shown = [informative(records[row.link.url]) for row in [*first, *sequence][:count]]
    return [
        Offer(
            url=row.link.url,
            text=row.link.anchor_text,
            heading=row.link.heading,
            context=row.link.context,
            linked_from=row.title or row.host,
            navigation=row.link.navigation,
            depth=min(r.link.depth for r in records[row.link.url]),
            referrers=len(referrers[row.link.url]),
            queued=row.link.url in waiting,
            fresh=row.link.url not in states,
        )
        for row in shown
    ]


def _relevant(
    stage: Stage,
    history: History,
    states: Mapping[str, LinkState],
    criteria: Iterable[Criterion],
) -> set[uuid.UUID]:
    """Documents whose links may serve ``criteria`` (see the module notes)."""
    chosen = list(criteria)
    keys = {criterion_key(c) for c in chosen}
    serves = keys | {c.criterion_id for c in chosen}
    searches = {r.identity for r in history.searches if record_keys(stage.brief, r) & keys}
    result: set[uuid.UUID] = set()
    for document in history.documents:
        state = states.get(document.url)
        if document.document_id is not None and (
            document.run_id == stage.run.run_id
            or set(document.evidence_keys) & keys
            or (document.found_by is not None and document.found_by in searches)
            or (state is not None and set(state.criterion_ids or ()) & serves)
        ):
            result.add(document.document_id)
    return result


async def record_choices(
    stage: Stage, shown: Iterable[Offer], chosen: Mapping[str, list[str]]
) -> None:
    """Mark chosen links selected in the planner's order, raising queued links chosen
    again; count offers of unqueued links not chosen."""
    project, policy = stage.brief.project_id, _policy(stage)
    rank = {url: i for i, url in enumerate(chosen)}
    async with stage.corpus.db.transaction() as session:
        states = await _states(session, project, policy)
        seq = 1 + max(
            (int((s.provenance or {}).get("priority", (0, 0))[0]) for s in states.values()),
            default=0,
        )
        for offer in {o.url: o for o in shown}.values():
            state = states.get(offer.url)
            if state is None:
                state = LinkState(
                    project_id=project,
                    policy_hash=policy,
                    url=offer.url,
                    status="offered",
                    offers=0,
                    attempts=0,
                    criterion_ids=[],
                    provenance=dict(stage.run.tags),
                )
                session.add(state)
            if offer.url in chosen and (state.status == "offered" or actionable(state)):
                if state.status == "offered":
                    state.status = "selected"
                state.criterion_ids = list(
                    dict.fromkeys(
                        [*(state.criterion_ids or []), *_stored(stage, chosen[offer.url])]
                    )
                )
                state.provenance = {**(state.provenance or {}), "priority": [seq, rank[offer.url]]}
            elif state.status == "offered":
                state.offers = (state.offers or 0) + 1


async def pending(stage: Stage) -> list[Candidate]:
    """Selected links still to fetch, in priority order (full mode only).

    A link whose URL was retained meanwhile is settled as fetched; one the policy
    now refuses is settled as denied; one deeper than the limit waits. Links to a
    site cooling in this run (``outcomes.cooling``) keep their order but go after
    the others; they stay pending."""
    brief = stage.brief
    if brief.mode is not Mode.FULL:
        return []
    policy = _policy(stage)
    retained = await stage.corpus.retained_urls(brief.project_id)
    denials: list[tuple[str, str]] = []
    result: list[Candidate] = []
    reached: list[str] = []
    async with stage.corpus.db.transaction() as session:
        states = await _states(session, brief.project_id, policy)
        rows = await _rows(session, brief.project_id)
        found: dict[str, list[_Row]] = {}
        for row in rows:
            found.setdefault(row.link.url, []).append(row)
        for state in sorted(states.values(), key=priority):
            if not actionable(state):
                continue
            if not _ours(stage, state):
                continue
            if state.url in retained:
                state.status = "fetched"
                reached.append(state.url)
                continue
            decision = decide(brief.source_policy, state.url)
            if not decision.permitted:
                state.status, state.last_error = "denied", decision.reason
                denials.append((state.url, decision.reason))
                continue
            referring = found.get(state.url, [])
            depth = min((r.link.depth for r in referring), default=brief.limits.max_link_depth + 1)
            if depth > brief.limits.max_link_depth:
                continue
            first = min(referring, key=lambda r: (r.link.depth, r.link.ordinal))
            query = Query("followed link", "", _ids(stage, state.criterion_ids or []))
            via = {
                "kind": "link",
                "link_ids": sorted(str(r.link.id) for r in referring),
                "policy_hash": policy,
            }
            result.append(Candidate(state.url, first.link.anchor_text, query, depth, via))
    for url, reason in denials:
        await stage.corpus.record_denial(stage.run, url, reason, policy)
    # A selected link to a stored document makes it eligible for a follow-up, unfetched.
    await stage.corpus.make_eligible(stage.run, brief, reached, "link")
    cool = cooling(await load(stage.corpus.db, brief.project_id), stage.run.run_id)
    return sorted(result, key=lambda c: host_of(c.url) in cool)


async def settle(stage: Stage, candidates: Iterable[Candidate], summary: RetainSummary) -> None:
    """Record what happened to each followed link."""
    project, policy = stage.brief.project_id, _policy(stage)
    async with stage.corpus.db.transaction() as session:
        states = await _states(session, project, policy)
        for candidate in candidates:
            state, outcome = states.get(candidate.url), summary.outcomes.get(candidate.url)
            if state is None or outcome is None:
                continue
            if outcome.status in {"retained", "unchanged"}:
                state.status, state.last_error = "fetched", None
            elif outcome.status == "denied":
                state.status, state.last_error = "denied", outcome.reason
            else:
                state.status, state.last_error = "failed", outcome.reason or "fetch failed"
                state.attempts = (state.attempts or 0) + 1 if outcome.recoverable else MAX_ATTEMPTS


async def release(stage: Stage, urls: Iterable[str]) -> None:
    """Selected links whose every gap is closed (exhausted, resolved or given a
    disposition) go back to offered: no longer
    queued work, never fetched for those gaps, still available to a later planning.
    Their records, criteria and offer history stay."""
    wanted = set(urls)
    if not wanted:
        return
    async with stage.corpus.db.transaction() as session:
        states = await _states(session, stage.brief.project_id, _policy(stage))
        for url in wanted:
            state = states.get(url)
            if state is not None and actionable(state):
                state.status = "offered"
                state.provenance = {
                    **(state.provenance or {}),
                    "released": "no open gap it served needs it",
                }


async def pending_count(stage: Stage) -> int:
    """Selected links not yet fetched that could still be followed; a link retained
    meanwhile through another path is not work left."""
    retained = await stage.corpus.retained_urls(stage.brief.project_id)
    async with stage.corpus.db.transaction() as session:
        states = await _states(session, stage.brief.project_id, _policy(stage))
    return sum(actionable(s) and s.url not in retained and _ours(stage, s) for s in states.values())


def _stored(stage: Stage, criterion_ids: Iterable[str]) -> list[str]:
    """What a selection records: criterion ids for a project-wide run (as before);
    stable criterion keys for an isolated one, since ids repeat across briefs."""
    if stage.scope_keys is None:
        return list(criterion_ids)
    by_id = {c.criterion_id: criterion_key(c) for c in stage.brief.criteria}
    return [by_id[i] for i in criterion_ids if i in by_id]


def _ours(stage: Stage, state: LinkState) -> bool:
    """An isolated run follows only links selected for its own criteria."""
    keys = stage.scope_keys
    return keys is None or bool(set(state.criterion_ids or ()) & keys)


def _ids(stage: Stage, stored: Iterable[str]) -> tuple[str, ...]:
    by_key = {criterion_key(c): c.criterion_id for c in stage.brief.criteria}
    return tuple(dict.fromkeys(by_key.get(v, v) for v in stored))
