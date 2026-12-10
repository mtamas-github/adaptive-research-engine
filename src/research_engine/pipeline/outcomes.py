"""What discovery achieved: searches, fetches and documents, by search and by site.

Read from records the pipeline already keeps (search and fetch dispatches with
their receipts, retained document versions, verified evidence, assessments) plus
two events: ``search_outcome`` (what a search's hits became when candidates were
chosen) and ``source_unreadable`` (a fetch that returned no readable text).
Nothing here is evidence; it plans discovery and is reported.

- Fetch attempts are classified: ``access`` (401/403/407/451), ``not_found``
  (404/410, or a host DNS says does not exist), ``rate_limited`` (429), ``transient`` (408/425/5xx, transport),
  ``unreadable`` (no readable text), ``robots`` (refused by robots.txt), ``other``
  and ``ok``.
- A document version is credited to the discovery action that fetched it. A later
  search returning the same URL counts it as already known, never as found.
- Document versions with no text (no passages, kept or withheld) are unreadable:
  they stay in the history but are not retained documents (``Corpus.retained_urls``).
- Within a run, a URL is not fetched again after a non-recoverable failure, nor
  after ``RUN_ATTEMPTS`` recoverable ones (``failed_urls``).
- Cooling (``cooling``) is temporary deprioritisation inside one run. A later run
  starts clear, but every earlier outcome stays visible in the summary.
"""

from __future__ import annotations

import json
import re
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import func, select

from research_engine.db.models import (
    AcquisitionDocument,
    AgentExecution,
    AuditEvent,
    Claim,
    Evidence,
    Source,
    SourcePassage,
    UsageRecord,
)
from research_engine.db.session import Database
from research_engine.pipeline.brief import Brief
from research_engine.pipeline.caller import canonical
from research_engine.services.retrieval import HOST_NOT_FOUND, INVALID_REDIRECT

ACCESS = frozenset({401, 403, 407, 451})
NOT_FOUND = frozenset({404, 410})
TRANSIENT = frozenset({408, 425, 500, 502, 503, 504})
# A URL whose failure cannot be cured by trying again within the same run.
FINAL = frozenset({"access", "not_found", "unreadable", "robots", "other"})
RUN_ATTEMPTS = 2  # recoverable failures allowed per URL in one run
SHORT_CHARS = 300  # readable, but short: reported, never refused for length
COOL_AFTER = 2  # unproductive outcomes in a run before a site or approach cools
COOL_ROUNDS = 3  # rounds a cooling lasts after its last unproductive outcome
SITE = re.compile(r"\bsite:(\S+)", re.IGNORECASE)


def host_of(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().removeprefix("www.")


def site_of(query: str) -> str | None:
    """The host a ``site:`` query is restricted to, if any."""
    match = SITE.search(query)
    return host_of("https://" + match.group(1).split("/")[0]) if match else None


def classify(status: int | None, error: str | None, blocked: str | None = None) -> str:
    if blocked:
        return "robots"
    if status == 200:
        return "ok"
    if status in ACCESS:
        return "access"
    if status in NOT_FOUND:
        return "not_found"
    if status == 429:
        return "rate_limited"
    if status is None and error and HOST_NOT_FOUND in error:
        return "not_found"
    if status is None and error and INVALID_REDIRECT in error:
        return "unreadable"  # the source answers, but its redirect leads nowhere usable
    if status in TRANSIENT or (status is None and error):
        return "transient"
    return "other"


@dataclass(frozen=True)
class Attempt:
    url: str
    host: str
    run_id: uuid.UUID
    kind: str
    at: datetime


@dataclass(frozen=True)
class SearchRecord:
    identity: str
    query: str
    language: str
    criterion_ids: tuple[str, ...]
    hits: int
    run_id: uuid.UUID
    at: datetime
    outcome: dict[str, Any] | None  # the search_outcome event, when recorded
    intent: str | None = None  # as declared by the proposer, when it gave one
    criterion_keys: tuple[str, ...] = ()  # stable criterion keys, when recorded

    @property
    def site(self) -> str | None:
        return site_of(self.query)


@dataclass(frozen=True)
class DocumentRecord:
    url: str
    host: str
    run_id: uuid.UUID | None
    readable_chars: int
    withheld: int
    evidence: int  # verified evidence links
    found_by: str | None  # the search identity that fetched it
    # Criterion keys of its verified evidence, one entry per link and key.
    evidence_keys: tuple[str, ...] = ()
    # Passages not yet extracted, or evidence not yet verified.
    pending: bool = False


@dataclass
class History:
    searches: list[SearchRecord] = field(default_factory=list)
    attempts: list[Attempt] = field(default_factory=list)
    documents: list[DocumentRecord] = field(default_factory=list)
    rounds: dict[uuid.UUID, list[datetime]] = field(default_factory=dict)

    def rounds_since(self, run_id: uuid.UUID, at: datetime) -> int:
        """Rounds of ``run_id`` assessed after ``at``."""
        return sum(t > at for t in self.rounds.get(run_id, []))


async def load(db: Database, project_id: uuid.UUID) -> History:
    history = History()
    async with db.transaction() as session:
        searches = (
            await session.execute(
                select(
                    AgentExecution.output,
                    AgentExecution.run_id,
                    AgentExecution.created_at,
                    AgentExecution.operation_key,
                )
                .where(
                    AgentExecution.project_id == project_id,
                    AgentExecution.agent == "search",
                    AgentExecution.status == "completed",
                )
                .order_by(AgentExecution.created_at)
            )
        ).all()
        usage_rows = (
            await session.execute(
                select(UsageRecord.operation_key, UsageRecord.details).where(
                    UsageRecord.project_id == project_id
                )
            )
        ).all()
        usage: dict[str, dict[str, Any]] = {key: details for key, details in usage_rows}
        fetches = (
            await session.execute(
                select(
                    AgentExecution.operation_key,
                    AgentExecution.output,
                    AgentExecution.run_id,
                    AgentExecution.error,
                    AgentExecution.created_at,
                )
                .where(AgentExecution.project_id == project_id, AgentExecution.agent == "fetch")
                .order_by(AgentExecution.created_at)
            )
        ).all()
        proposals = (
            await session.scalars(
                select(AgentExecution.output).where(
                    AgentExecution.project_id == project_id,
                    AgentExecution.agent.in_(("planner", "assessor")),
                    AgentExecution.status == "completed",
                )
            )
        ).all()
        events = (
            await session.execute(
                select(
                    AuditEvent.event, AuditEvent.details, AuditEvent.run_id, AuditEvent.created_at
                )
                .where(
                    AuditEvent.project_id == project_id,
                    AuditEvent.event.in_(("search_outcome", "source_unreadable", "round_assessed")),
                )
                .order_by(AuditEvent.created_at)
            )
        ).all()
        documents = (
            await session.execute(
                select(
                    AcquisitionDocument.id,
                    Source.canonical_url,
                    AcquisitionDocument.provenance,
                    func.coalesce(func.max(SourcePassage.end_offset), 0),
                    func.count(SourcePassage.id).filter(SourcePassage.text.is_(None)),
                )
                .join(Source, Source.id == AcquisitionDocument.source_id)
                .outerjoin(
                    SourcePassage, SourcePassage.acquisition_document_id == AcquisitionDocument.id
                )
                .where(AcquisitionDocument.project_id == project_id)
                .group_by(AcquisitionDocument.id, Source.canonical_url)
            )
        ).all()
        evidence_rows = (
            await session.execute(
                select(
                    SourcePassage.acquisition_document_id,
                    Evidence.verification_status,
                    Claim.provenance["criterion_keys"],
                )
                .select_from(Evidence)
                .join(SourcePassage, SourcePassage.id == Evidence.passage_id)
                .join(Claim, Claim.id == Evidence.claim_id)
                .where(
                    Evidence.project_id == project_id,
                    Evidence.verification_status.in_(("verified", "unverified")),
                )
            )
        ).all()
        unextracted = set(
            (
                await session.scalars(
                    select(SourcePassage.acquisition_document_id).where(
                        SourcePassage.project_id == project_id,
                        SourcePassage.text.is_not(None),
                        ~SourcePassage.provenance.has_key("extracted_for"),
                    )
                )
            ).all()
        )
        evidence: Counter[Any] = Counter()
        evidence_keys: dict[Any, list[str]] = {}
        pending: set[Any] = set(unextracted)
        for document, status, keys in evidence_rows:
            if status == "unverified":
                pending.add(document)
                continue
            evidence[document] += 1
            evidence_keys.setdefault(document, []).extend(k for k in keys or () if k)
    tags = _proposed_criteria(proposals)
    outcomes = {e[1].get("identity"): e[1] for e in events if e[0] == "search_outcome"}
    for output, run_id, at, key in searches:
        output = output or {}
        query = output.get("query") or ""
        ids = tuple(output.get("criterion_ids") or tags.get(_normal(query), ()))
        hits = int((usage.get(key) or {}).get("hits") or 0)
        history.searches.append(
            SearchRecord(
                identity=output.get("identity") or "",
                query=query,
                language=output.get("language") or "",
                criterion_ids=ids,
                hits=hits,
                run_id=run_id,
                at=at,
                outcome=outcomes.get(output.get("identity")),
                intent=output.get("intent") or None,
                criterion_keys=tuple(output.get("criterion_keys") or ()),
            )
        )
    unreadable = {(e[2], e[1].get("url")) for e in events if e[0] == "source_unreadable"}
    for key, output, run_id, error, at in fetches:
        url = (output or {}).get("identity") or ""
        details = usage.get(key) or {}
        kind = classify(details.get("status"), error, details.get("blocked"))
        if kind == "ok" and (run_id, url) in unreadable:
            kind = "unreadable"
        history.attempts.append(Attempt(url, host_of(url), run_id, kind, at))
    for document_id, url, provenance, length, withheld in documents:
        provenance = provenance or {}
        via = provenance.get("discovered_via") or {}
        run = provenance.get("run_id")
        history.documents.append(
            DocumentRecord(
                url=url,
                host=host_of(url),
                run_id=uuid.UUID(run) if run else None,
                readable_chars=int(length or 0),
                withheld=int(withheld or 0),
                evidence=int(evidence.get(document_id, 0)),
                found_by=via.get("search") if via.get("kind") == "search" else None,
                evidence_keys=tuple(evidence_keys.get(document_id, ())),
                pending=document_id in pending,
            )
        )
    for event, _details, run_id, at in events:
        if event == "round_assessed" and run_id is not None:
            history.rounds.setdefault(run_id, []).append(at)
    return history


def _normal(text: str) -> str:
    return " ".join(text.lower().split())


def _proposed_criteria(outputs: Any) -> dict[str, tuple[str, ...]]:
    """Criterion ids of queries the planner or assessor proposed, by query text.

    Searches recorded before criterion ids were stored get theirs from here."""
    tags: dict[str, tuple[str, ...]] = {}
    for output in outputs:
        try:
            value = json.loads((output or {}).get("text") or "")
        except (TypeError, ValueError):
            continue
        if not isinstance(value, dict):
            continue
        queries = list(value.get("queries") or [])
        for criterion in value.get("criteria") or []:
            for query in criterion.get("next_queries") or []:
                ids = query.get("criterion_ids") or [criterion.get("criterion_id")]
                queries.append({**query, "criterion_ids": ids})
        for query in queries:
            if isinstance(query, dict) and query.get("text"):
                ids = tuple(i for i in query.get("criterion_ids") or () if isinstance(i, str))
                tags.setdefault(_normal(query["text"]), ids)
    return tags


# --------------------------------------------------------------------------- run rules


def failed_urls(history: History, run_id: uuid.UUID) -> set[str]:
    """URLs not to fetch again in this run."""
    recoverable: Counter[str] = Counter()
    final: set[str] = set()
    for attempt in history.attempts:
        if attempt.run_id != run_id or attempt.kind == "ok":
            continue
        if attempt.kind in FINAL:
            final.add(attempt.url)
        else:
            recoverable[attempt.url] += 1
    return final | {url for url, n in recoverable.items() if n >= RUN_ATTEMPTS}


def search_new_documents(history: History, identity: str) -> int:
    return sum(d.found_by == identity and d.readable_chars > 0 for d in history.documents)


def cooling(history: History, run_id: uuid.UUID) -> dict[str, str]:
    """Hosts deprioritised in this run, with the reason.

    - A host cools after ``COOL_AFTER`` access refusals, unreadable documents,
      not-found pages or rate limits in this run, when nothing readable came from it
      in this run. Transient errors never cool a host.
    - A ``site:`` approach cools after ``COOL_AFTER`` site-restricted searches in this
      run that added no readable document.
    - Each cooling lasts ``COOL_ROUNDS`` rounds after its last unproductive outcome.
    Cooling only reorders and skips discovery; it never permits anything."""
    readable = {d.host for d in history.documents if d.run_id == run_id and d.readable_chars > 0}
    result: dict[str, str] = {}
    failures: dict[str, list[Attempt]] = {}
    for attempt in history.attempts:
        if attempt.run_id == run_id and attempt.kind in {
            "access",
            "unreadable",
            "not_found",
            "rate_limited",
        }:
            failures.setdefault(attempt.host, []).append(attempt)
    for host, attempts in failures.items():
        if len(attempts) < COOL_AFTER or host in readable:
            continue
        if history.rounds_since(run_id, attempts[-1].at) < COOL_ROUNDS:
            kinds = Counter(a.kind for a in attempts)
            result[host] = "site cooling: " + ", ".join(f"{n} {k}" for k, n in kinds.items())
    unproductive: dict[str, list[SearchRecord]] = {}
    for record in history.searches:
        if record.run_id == run_id and record.site and record.outcome is not None:
            if not search_new_documents(history, record.identity):
                unproductive.setdefault(record.site, []).append(record)
    for site, records in unproductive.items():
        if site in result or len(records) < COOL_AFTER:
            continue
        if history.rounds_since(run_id, records[-1].at) < COOL_ROUNDS:
            result[site] = f"site: searches cooling: {len(records)} added nothing readable"
    return result


# Kinds that mean this exact URL will not yield a document if fetched again soon.
UNREACHABLE = frozenset({"access", "robots", "unreadable", "not_found"})


def unreachable(history: History) -> dict[str, Attempt]:
    """Exact URLs whose latest fetch outcome is a permanent kind (access refusal,
    robots.txt, unreadable content, missing page), with that attempt. Transient
    failures and rate limits are not listed: they stay retryable. Exact URL identity
    only; other pages of the same host stay discoverable."""
    latest: dict[str, Attempt] = {}
    for attempt in history.attempts:
        latest[attempt.url] = attempt  # attempts are in time order
    return {url: a for url, a in latest.items() if a.kind in UNREACHABLE}


# --------------------------------------------------------------------------- summary


def summary(
    history: History,
    brief: Brief,
    run_id: uuid.UUID | None,
    denied_hosts: dict[str, int],
    passages_not_extracted: int,
) -> dict[str, Any]:
    """The discovery summary the assessor and the continuation planner receive."""
    policy = brief.source_policy
    open_web = policy.default is not None
    reviewed = sorted({r.domain for r in policy.rules} | set(policy.permitted_hosts))
    cool = cooling(history, run_id) if run_id else {}
    return {
        "open_web": open_web,
        "source_scope": (
            "open web: any public site not denied may be retained (passages only); the "
            "reviewed publishers have their own reviewed rules"
            if open_web
            else "allowlist: only the reviewed publishers may be retained"
        ),
        "reviewed_publishers": reviewed,
        "documents_retained": sum(d.readable_chars > 0 for d in history.documents),
        "unreadable_documents": sum(d.readable_chars == 0 for d in history.documents)
        + sum(a.kind == "unreadable" for a in history.attempts),
        "passages_not_extracted": passages_not_extracted,
        "denied_hosts": denied_hosts,
        "searches": [_search_entry(history, s, run_id) for s in history.searches],
        "sites": _sites(history, cool),
        "intents": _intents(history, brief, run_id),
        "unreachable": _unreachable_entries(history, run_id),
    }


def _intents(history: History, brief: Brief, run_id: uuid.UUID | None) -> list[dict[str, Any]]:
    from research_engine.pipeline.intents import intent_entries  # intents builds on History

    return intent_entries(history, brief, run_id)


def _unreachable_entries(history: History, run_id: uuid.UUID | None) -> list[dict[str, Any]]:
    rows = sorted(unreachable(history).values(), key=lambda a: a.at, reverse=True)
    return [
        {
            "url": a.url,
            "outcome": a.kind,
            **({"earlier_run": True} if run_id is not None and a.run_id != run_id else {}),
        }
        for a in rows[:UNREACHABLE_LISTED]
    ]


UNREACHABLE_LISTED = 30


def _search_entry(
    history: History, record: SearchRecord, run_id: uuid.UUID | None
) -> dict[str, Any]:
    entry: dict[str, Any] = {"query": record.query, "language": record.language}
    if record.criterion_ids:
        entry["criteria"] = list(record.criterion_ids)
    entry["results"] = record.hits
    if run_id is not None and record.run_id != run_id:
        entry["earlier_run"] = True
    if record.outcome is None:
        entry["outcome"] = "not recorded"
        return entry
    selected = list(record.outcome.get("selected") or [])
    new = [d for d in history.documents if d.found_by == record.identity]
    failed = {a.url: a.kind for a in history.attempts if a.run_id == record.run_id}
    entry["new_documents"] = sum(d.readable_chars > 0 for d in new)
    for name, value in (
        ("already_known", record.outcome.get("known", 0)),
        ("refused", record.outcome.get("denied", 0)),
        ("failed", sum(failed.get(u, "ok") not in {"ok", "unreadable"} for u in selected)),
        ("unreadable", sum(failed.get(u) == "unreadable" for u in selected)),
        ("evidence", sum(d.evidence for d in new)),
    ):
        if value:
            entry[name] = value
    return entry


def _sites(history: History, cool: dict[str, str]) -> list[dict[str, Any]]:
    stats: dict[str, Counter[str]] = {}
    for record in history.searches:
        if record.site:
            stats.setdefault(record.site, Counter())["site_searches"] += 1
    for attempt in history.attempts:
        bucket = stats.setdefault(attempt.host, Counter())
        bucket["fetches"] += 1
        if attempt.kind not in {"ok", "unreadable"}:
            bucket[attempt.kind] += 1
    for document in history.documents:
        bucket = stats.setdefault(document.host, Counter())
        if document.readable_chars == 0:
            bucket["unreadable"] += 1
            continue
        bucket["readable_documents"] += 1
        bucket["short_documents"] += document.readable_chars < SHORT_CHARS
        bucket["documents_without_evidence"] += document.evidence == 0
        bucket["withheld_passages"] += document.withheld
        bucket["evidence"] += document.evidence
    for attempt in history.attempts:
        if attempt.kind == "unreadable":
            stats.setdefault(attempt.host, Counter())["unreadable"] += 1
    rows = []
    for host, bucket in stats.items():
        row: dict[str, Any] = {"site": host, **{k: v for k, v in sorted(bucket.items()) if v}}
        if host in cool:
            row["cooling"] = cool[host]
        rows.append(row)
    rows.sort(
        key=lambda r: (
            "cooling" not in r,
            -(r.get("site_searches", 0) + r.get("fetches", 0)),
            r["site"],
        )
    )
    return rows


def fit(discovery: dict[str, Any], max_chars: int) -> dict[str, Any]:
    """Shrink the summary to ``max_chars`` without dropping it: earlier runs' searches
    go first, then the oldest of this run's (the newest ten stay), then the least
    active sites (cooling sites stay), then the reviewed-publisher list. What was
    left out is counted."""
    value = {**discovery, "searches": list(discovery.get("searches", []))}
    value["sites"] = list(discovery.get("sites", []))
    value["intents"] = list(discovery.get("intents", []))
    value["unreachable"] = list(discovery.get("unreachable", []))
    absent = [k for k in ("intents", "unreachable") if k not in discovery]
    omitted: Counter[str] = Counter()

    def size() -> int:
        return len(canonical({"discovery": {**value, "omitted": dict(omitted)}}))

    searches = value["searches"]
    while size() > max_chars and any(s.get("earlier_run") for s in searches):
        searches.remove(next(s for s in searches if s.get("earlier_run")))
        omitted["searches"] += 1
    while size() > max_chars and len(searches) > 10:
        searches.pop(0)
        omitted["searches"] += 1
    sites = value["sites"]
    while size() > max_chars and len(sites) > 5:
        index = max(i for i, s in enumerate(sites) if "cooling" not in s or i >= 5)
        sites.pop(index)
        omitted["sites"] += 1
    intents = value["intents"]  # cooling and exhausted intents come first and stay
    while size() > max_chars and len(intents) > 10:
        intents.pop()
        omitted["intents"] += 1
    gone = value["unreachable"]
    while size() > max_chars and len(gone) > 10:
        gone.pop()
        omitted["unreachable"] += 1
    if size() > max_chars and value.get("reviewed_publishers"):
        omitted["reviewed_publishers"] = len(value["reviewed_publishers"])
        value["reviewed_publishers"] = []
    if size() > max_chars and any("recent" in i for i in intents):
        intents[:] = [{k: v for k, v in i.items() if k != "recent"} for i in intents]
    while size() > max_chars and len(intents) > 5:
        intents.pop()
        omitted["intents"] += 1
    while size() > max_chars and searches:
        searches.pop(0)
        omitted["searches"] += 1
    while size() > max_chars and sites:
        sites.pop()
        omitted["sites"] += 1
    while size() > max_chars and gone:
        gone.pop()
        omitted["unreachable"] += 1
    while size() > max_chars and intents:
        intents.pop()
        omitted["intents"] += 1
    if omitted:
        value["omitted"] = dict(omitted)
    for key in absent:
        del value[key]
    return value
