"""What the project knows, reloaded from the database (plan §4.4: persist, reload, report).

- Admissible evidence: verified links on documents that are not quarantined.
- Assessments: ``audit_events`` ``round_assessed``, keyed by criterion text, so the
  latest one serves any later run or mode of the project. Each carries the
  signature of the evidence it saw; a different current signature makes it stale.
- Integrity: originals and passages are re-hashed before a report; a mismatch
  quarantines that document.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import func, select
from sqlalchemy.orm import aliased

from research_engine.db.models import (
    AcquisitionDocument,
    AgentExecution,
    AuditEvent,
    Claim,
    Evidence,
    Source,
    SourceDocument,
    SourcePassage,
)
from research_engine.db.session import Database
from research_engine.pipeline import outcomes
from research_engine.pipeline.brief import Brief
from research_engine.pipeline.corpus import criterion_key, digest
from research_engine.pipeline.outcome import CriterionState, CriterionStatus
from research_engine.pipeline.repository import RunState, owned


@dataclass(frozen=True)
class EvidenceItem:
    evidence_id: uuid.UUID
    claim: str
    stance: str
    criterion_ids: tuple[str, ...]
    document_id: uuid.UUID
    url: str
    title: str
    time_period: str | None = None
    units: str | None = None


@dataclass(frozen=True)
class Assessment:
    states: dict[str, CriterionState]
    signature: str


@dataclass(frozen=True)
class RunCounts:
    documents: int
    verified_links: int
    languages: frozenset[str]


DISCOVERY_HOSTS = 15


def signature(evidence: list[EvidenceItem]) -> str:
    return digest(",".join(sorted(str(e.evidence_id) for e in evidence)))


class Knowledge:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def evidence(self, brief: Brief) -> list[EvidenceItem]:
        """Verified, admissible evidence for the brief's criteria, oldest first.

        - A link verified only as part of an evidence set is admissible while every
          link its set needed is admissible too.
        - The title is the one read from the cited version itself; else the latest
          title read from another admissible version of the same source; else the
          source's search-result title. Each item keeps its own document version.
        """
        ids_by_key = {criterion_key(c): c.criterion_id for c in brief.criteria}
        other = aliased(AcquisitionDocument)
        read_title = other.provenance["document_metadata"]["title"].astext
        source_title = (
            select(read_title)
            .where(
                other.source_id == Source.id,
                read_title.is_not(None),
                ~other.provenance.has_key("quarantined"),
            )
            .order_by(other.created_at.desc(), other.id)
            .limit(1)
            .correlate(Source)
            .scalar_subquery()
        )
        async with self.db.transaction() as session:
            rows = (
                await session.execute(
                    select(
                        Evidence.id,
                        Claim.text,
                        Evidence.stance,
                        Claim.provenance,
                        AcquisitionDocument.id,
                        Source.canonical_url,
                        func.coalesce(
                            AcquisitionDocument.provenance["document_metadata"]["title"].astext,
                            source_title,
                            Source.title,
                        ),
                        Claim.time_period,
                        Claim.units,
                        Evidence.provenance["verdict"]["support_basis"].astext,
                        Evidence.provenance["verdict"]["evidence_set"]["needed"],
                    )
                    .join(Claim, Claim.id == Evidence.claim_id)
                    .join(SourcePassage, SourcePassage.id == Evidence.passage_id)
                    .join(
                        AcquisitionDocument,
                        AcquisitionDocument.id == SourcePassage.acquisition_document_id,
                    )
                    .join(Source, Source.id == Evidence.source_id)
                    .where(
                        Evidence.project_id == brief.project_id,
                        Evidence.verification_status == "verified",
                        ~AcquisitionDocument.provenance.has_key("quarantined"),
                    )
                    .order_by(Evidence.created_at, Evidence.id)
                )
            ).all()
        admissible = {str(row[0]) for row in rows}
        items = []
        for row in rows:
            evidence_id, claim, stance, provenance, document_id, url, title, period, units = row[:9]
            basis, needed = row[9], row[10]
            if basis == "collective" and not set(needed or ()) <= admissible:
                continue  # its set lost a needed link (for example to quarantine)
            keys = provenance.get("criterion_keys", [])
            criteria = tuple(ids_by_key[k] for k in keys if k in ids_by_key)
            if criteria:
                items.append(
                    EvidenceItem(
                        evidence_id, claim, stance, criteria, document_id, url, title, period, units
                    )
                )
        return items

    # ------------------------------------------------------------------ assessments

    async def save_assessment(
        self,
        run: RunState,
        brief: Brief,
        round_no: int,
        assessment: Assessment,
        refresh: bool = False,
    ) -> None:
        """``refresh``: a reassessment of some criteria within a round (after a child
        investigation ran), not a round of its own."""
        by_id = {c.criterion_id: criterion_key(c) for c in brief.criteria}
        async with self.db.transaction() as session:
            session.add(
                AuditEvent(
                    project_id=run.project_id,
                    run_id=run.run_id,
                    actor="pipeline",
                    event="round_assessed",
                    details={
                        "round": round_no,
                        **({"refresh": True} if refresh else {}),
                        "signature": assessment.signature,
                        "criteria": {
                            by_id[cid]: _state_json(state)
                            for cid, state in assessment.states.items()
                        },
                    },
                )
            )

    async def assessed_by(self, run_id: uuid.UUID) -> bool:
        """Whether this run has saved an assessment yet."""
        async with self.db.transaction() as session:
            found = await session.scalar(
                select(AuditEvent.id)
                .where(AuditEvent.run_id == run_id, AuditEvent.event == "round_assessed")
                .limit(1)
            )
        return found is not None

    async def latest_states(
        self, project_id: uuid.UUID, keys: frozenset[str]
    ) -> dict[str, CriterionState]:
        """The newest saved state of each criterion key, from any run of the project
        (a follow-up's parent criteria)."""
        async with self.db.transaction() as session:
            rows = (
                await session.scalars(
                    select(AuditEvent.details)
                    .where(
                        AuditEvent.project_id == project_id,
                        AuditEvent.event == "round_assessed",
                    )
                    .order_by(AuditEvent.created_at.desc())
                )
            ).all()
        found: dict[str, CriterionState] = {}
        for row in rows:
            for key in keys - found.keys():
                if key in row["criteria"]:
                    found[key] = _state_from_json(key, row["criteria"][key])
        return found

    async def latest_assessment(self, brief: Brief) -> Assessment | None:
        """The newest saved assessment of the brief's criteria, from any run of the project.

        Strategic tasks of one project assess different criteria, so the newest
        assessment covering all of this brief's criteria wins, then the newest
        covering any of them.
        """
        keys = {criterion_key(c) for c in brief.criteria}
        async with self.db.transaction() as session:
            rows = (
                await session.scalars(
                    select(AuditEvent.details)
                    .where(
                        AuditEvent.project_id == brief.project_id,
                        AuditEvent.event == "round_assessed",
                    )
                    .order_by(AuditEvent.created_at.desc())
                )
            ).all()
        full = [r for r in rows if keys <= r["criteria"].keys()]
        chosen = (full or [r for r in rows if keys & r["criteria"].keys()] or [None])[0]
        if chosen is None:
            return None
        saved = chosen["criteria"]
        states = {
            c.criterion_id: _state_from_json(c.criterion_id, saved[criterion_key(c)])
            for c in brief.criteria
            if criterion_key(c) in saved
        }
        return Assessment(states, chosen["signature"])

    # ------------------------------------------------------------------ integrity

    async def quarantine_broken(self, project_id: uuid.UUID) -> list[str]:
        """Re-hash retained originals and passages; quarantine documents that changed."""
        async with self.db.transaction() as session:
            documents = (
                await session.scalars(
                    select(AcquisitionDocument).where(
                        AcquisitionDocument.project_id == project_id,
                        ~AcquisitionDocument.provenance.has_key("quarantined"),
                    )
                )
            ).all()
            problems = []
            for document in documents:
                problem = await self._check(session, document)
                if problem:
                    document.provenance = {**document.provenance, "quarantined": problem}
                    problems.append(problem)
            return problems

    async def _check(self, session: Any, document: AcquisitionDocument) -> str | None:
        if document.original_document_id is not None:
            original = await session.get(SourceDocument, document.original_document_id)
            if not await asyncio.to_thread(_file_matches, original.location, original.content_hash):
                return f"retained original of document {document.id} failed its hash check"
        passages = await session.scalars(
            select(SourcePassage).where(
                SourcePassage.acquisition_document_id == document.id,
                SourcePassage.text.is_not(None),
            )
        )
        for passage in passages:
            if digest(passage.text or "") != passage.content_hash:
                return f"passage {passage.id} of document {document.id} failed its hash check"
        return None

    # ------------------------------------------------------------------ reporting facts

    async def run_counts(self, run: RunState) -> RunCounts:
        async with self.db.transaction() as session:
            documents = await session.scalar(
                select(func.count()).where(
                    AcquisitionDocument.project_id == run.project_id,
                    owned(AcquisitionDocument.provenance, run),
                )
            )
            verified = await session.scalar(
                select(func.count()).where(
                    Evidence.project_id == run.project_id,
                    Evidence.verification_status == "verified",
                    owned(Evidence.provenance, run),
                )
            )
            languages = await session.scalars(
                select(AgentExecution.output["language"].astext).where(
                    AgentExecution.project_id == run.project_id,
                    AgentExecution.run_id == run.run_id,
                    AgentExecution.agent == "search",
                    AgentExecution.status == "completed",
                )
            )
            return RunCounts(documents or 0, verified or 0, frozenset(x for x in languages if x))

    async def searched(
        self, project_id: uuid.UUID, run_id: uuid.UUID | None = None
    ) -> tuple[list[tuple[str, str]], int]:
        """Completed searches as (query, language), oldest first: those of ``run_id``
        (every search of the project when None), and how many other distinct
        searches the project's other executions ran."""
        async with self.db.transaction() as session:
            rows = await session.execute(
                select(
                    AgentExecution.output["query"].astext,
                    AgentExecution.output["language"].astext,
                    AgentExecution.run_id,
                )
                .where(
                    AgentExecution.project_id == project_id,
                    AgentExecution.agent == "search",
                    AgentExecution.status == "completed",
                )
                .order_by(AgentExecution.created_at)
            )
            found = [(q, lang, r) for q, lang, r in rows if q]
        own = list(dict.fromkeys((q, lang) for q, lang, r in found if run_id in (None, r)))
        others = {(q, lang) for q, lang, r in found if r != run_id} - set(own)
        return own, len(others) if run_id is not None else 0

    async def discovery(self, brief: Brief, run_id: uuid.UUID | None = None) -> dict[str, Any]:
        """What discovery has done so far, for the assessor and the continuation planner
        to adapt the search strategy (``pipeline.outcomes``): source scope, every search
        with its outcome, sites with their outcomes and any cooling in ``run_id``.
        Outcomes only: none of it is evidence."""
        project = brief.project_id
        async with self.db.transaction() as session:
            denied = await session.scalars(
                select(AuditEvent.details["url"].astext).where(
                    AuditEvent.project_id == project, AuditEvent.event == "source_denied"
                )
            )
            unreadable = await session.scalar(
                select(func.count()).where(
                    SourcePassage.project_id == project,
                    SourcePassage.provenance.has_key("extraction_skipped"),
                )
            )
        hosts: dict[str, int] = {}
        for url in denied:
            host = urlsplit(url or "").hostname or ""
            hosts[host] = hosts.get(host, 0) + 1
        top = dict(sorted(hosts.items(), key=lambda i: -i[1])[:DISCOVERY_HOSTS])
        history = await outcomes.load(self.db, project)
        return outcomes.summary(history, brief, run_id, top, unreadable or 0)

    async def languages_searched(self, project_id: uuid.UUID) -> set[str]:
        return {language for _, language in (await self.searched(project_id))[0]}

    async def unverified_links(
        self, project_id: uuid.UUID, keys: frozenset[str] | None = None
    ) -> int:
        """Unverified evidence links; with ``keys``, only those of claims serving one of
        these criteria."""
        if keys is not None:
            async with self.db.transaction() as session:
                rows = await session.scalars(
                    select(Claim.provenance)
                    .join(Evidence, Evidence.claim_id == Claim.id)
                    .where(
                        Evidence.project_id == project_id,
                        Evidence.verification_status == "unverified",
                    )
                )
                return sum(1 for p in rows if set((p or {}).get("criterion_keys") or ()) & keys)
        async with self.db.transaction() as session:
            return (
                await session.scalar(
                    select(func.count()).where(
                        Evidence.project_id == project_id,
                        Evidence.verification_status == "unverified",
                    )
                )
                or 0
            )


def _file_matches(location: str, expected_hash: str) -> bool:
    path = Path(location)
    return path.is_file() and digest(path.read_bytes()) == expected_hash


def _state_json(state: CriterionState) -> dict[str, Any]:
    return {
        "status": state.status.value,
        "answer": state.answer,
        "evidence_ids": [str(i) for i in state.evidence_ids],
        "gaps": list(state.gaps),
        "stale": state.stale,
        "search_value": state.search_value,
        "search_value_reason": state.search_value_reason,
    }


def _state_from_json(criterion_id: str, value: dict[str, Any]) -> CriterionState:
    return CriterionState(
        criterion_id=criterion_id,
        status=CriterionStatus(value["status"]),
        answer=value["answer"],
        evidence_ids=tuple(uuid.UUID(i) for i in value["evidence_ids"]),
        gaps=tuple(value["gaps"]),
        stale=value["stale"],
        search_value=value.get("search_value", "high"),
        search_value_reason=value.get("search_value_reason", ""),
    )
