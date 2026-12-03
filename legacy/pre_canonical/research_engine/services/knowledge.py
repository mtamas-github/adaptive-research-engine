"""Original-source checks and transactional persistence of extracted knowledge."""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from research_engine.agents.schemas import Extraction, Verification
from research_engine.db.models import (
    Assumption,
    AuditEvent,
    Claim,
    Evidence,
    Finding,
    Opportunity,
    ResearchQuestion,
    ResearchTask,
    Risk,
    Source,
    SourceDocument,
)
from research_engine.services.document_text import normalize_text, reject_nul
from research_engine.services.documents import DocumentStore
from research_engine.services.retrieval import UnsafeURL, canonical_url
from research_engine.services.tasks import canonical_key, canonical_text
from research_engine.workers.base import RetrievedSource


def passage_present(excerpt: str, original: str) -> bool:
    return bool(excerpt.strip()) and " ".join(excerpt.split()) in " ".join(original.split())


def verified_claim(kind: str, excerpt: str, original: str, result: Verification) -> bool:
    return (
        kind == "direct"
        and passage_present(excerpt, original)
        and result.supported
        and result.jurisdiction_matches
        and result.scope_matches
        and result.time_matches
    )


async def persist_source(
    session: AsyncSession,
    project_id: uuid.UUID,
    source: RetrievedSource,
    original: bytes | None,
    store: DocumentStore,
    *,
    issue: dict[str, Any] | None = None,
) -> Source:
    reject_nul(source.url)  # Never rewrite a source identity.
    transforms = {}
    updates = {}
    for field in ("title", "publisher", "published_at", "jurisdiction"):
        value = getattr(source, field)
        if value is not None:
            updates[field], transform = normalize_text(value)
            if transform["replacement_count"]:
                transforms[field] = transform
    source = source.model_copy(update=updates)
    url = canonical_url(source.url)
    await session.execute(
        insert(Source)
        .values(
            project_id=project_id,
            original_url=source.url,
            canonical_url=url,
            title=source.title,
            publisher=source.publisher,
            published_at=source.published_at,
            jurisdiction=source.jurisdiction,
            retrieval_status="retrieved" if original else "inaccessible",
        )
        .on_conflict_do_nothing(index_elements=["project_id", "canonical_url"])
    )
    record = await session.scalar(
        select(Source)
        .where(Source.project_id == project_id, Source.canonical_url == url)
        .with_for_update()
    )
    assert record is not None
    if transforms:
        record.provenance = {**record.provenance, "metadata_normalization": transforms}
    if issue:
        record.retrieval_status = issue["status"]
        record.provenance = {**record.provenance, "retrieval_issue": issue}
    if original is not None:
        record.retrieval_status = "retrieved"
        digest = hashlib.sha256(original).hexdigest()
        if record.content_hash and record.content_hash != digest:
            record.version += 1
        record.content_hash = digest
        record.retrieved_at = datetime.now(UTC)
        record.license_constraints = (
            "Preservation explicitly permitted"
            if source.preservation_permitted
            else "Original not retained; permission not granted"
        )
        if source.preservation_permitted:
            digest, location = store.put(project_id, original)
            record.content_hash, record.document_location = digest, location
            await session.execute(
                insert(SourceDocument)
                .values(
                    project_id=project_id,
                    source_id=record.id,
                    content_hash=digest,
                    location=location,
                    byte_size=len(original),
                )
                .on_conflict_do_nothing(index_elements=["source_id", "content_hash"])
            )
    return record


async def persist_extraction(
    session: AsyncSession,
    task: ResearchTask,
    extraction: Extraction,
    sources: dict[str, Source],
    verifications: dict[str, dict[str, Any]],
) -> list[Evidence]:
    reject_nul(extraction.model_dump(mode="json"))
    evidence_records: list[Evidence] = []
    for index, proposed in enumerate(extraction.claims):
        checks = []
        references: list[Source | None] = []
        rejected = []
        for j, reference in enumerate(proposed.evidence):
            check = dict(verifications.get(f"{index}:{j}", {}))
            try:
                source = sources.get(canonical_url(reference.source_url))
            except (UnsafeURL, ValueError) as exc:
                source = None
                issue = {
                    "reference": j,
                    "source_url": reference.source_url,
                    "status": "rejected",
                    "reason": str(exc),
                    "error_type": type(exc).__name__,
                }
                rejected.append(issue)
                session.add(
                    AuditEvent(
                        project_id=task.project_id,
                        task_id=task.id,
                        actor="verification",
                        event="source_rejected",
                        details={"claim_index": index, **issue},
                    )
                )
                check.update(verified=False, rationale=str(exc), source_status="rejected")
            if source is None or source.retrieval_status != "retrieved":
                check["verified"] = False
                check.setdefault("rationale", "Original source is missing or inaccessible")
            if reference.source_url.startswith("https://documents.invalid/"):
                check["verified"] = False
            checks.append(check)
            references.append(source)
        supported = any(
            c.get("verified") and e.stance == "supporting"
            for c, e in zip(checks, proposed.evidence, strict=True)
        )
        opposed = any(
            c.get("verified") and e.stance == "opposing"
            for c, e in zip(checks, proposed.evidence, strict=True)
        )
        status = "disputed" if opposed else "supported" if supported else "unsupported"
        if proposed.kind == "inference" and supported:
            status = "conditional"
        claim = Claim(
            project_id=task.project_id,
            task_id=task.id,
            text=proposed.text,
            jurisdiction=proposed.jurisdiction,
            time_period=proposed.time_period,
            units=proposed.units,
            kind=proposed.kind,
            status=status,
            confidence_rationale="; ".join(
                str(c.get("rationale", "Missing original source")) for c in checks
            ),
            provenance={"rejected_references": rejected} if rejected else {},
        )
        session.add(claim)
        await session.flush()
        for j, reference in enumerate(proposed.evidence):
            source = references[j]
            if source is None:
                continue
            document_id = (
                await session.scalar(
                    select(SourceDocument.id).where(
                        SourceDocument.project_id == task.project_id,
                        SourceDocument.source_id == source.id,
                        SourceDocument.content_hash == source.content_hash,
                    )
                )
                if source.content_hash
                else None
            )
            check = checks[j]
            evidence = Evidence(
                project_id=task.project_id,
                source_id=source.id,
                document_id=document_id,
                claim_id=claim.id,
                locator=reference.locator,
                excerpt=reference.excerpt,
                stance=reference.stance,
                verification_status="verified" if check.get("verified") else "unsupported",
                provenance={
                    "verification": check,
                    "source_content_hash": source.content_hash,
                    "source_snapshot": {
                        "url": source.canonical_url,
                        "title": source.title,
                        "publisher": source.publisher,
                        "published_at": source.published_at,
                        "jurisdiction": source.jurisdiction,
                        "retrieved_at": source.retrieved_at.isoformat(),
                        "content_hash": source.content_hash,
                    },
                    "source_title": source.title,
                    "source_url": source.canonical_url,
                },
            )
            session.add(evidence)
            evidence_records.append(evidence)
        if opposed:
            from research_engine.services.assessments import challenge_claims

            previous = [
                str(c.id)
                for c in await session.scalars(
                    select(Claim).where(Claim.project_id == task.project_id, Claim.id != claim.id)
                )
                if canonical_text(c.text) == canonical_text(claim.text)
            ]
            await challenge_claims(
                session,
                task.project_id,
                previous,
                "New independently verified opposing evidence: " + str(claim.id),
            )
        session.add(
            Finding(
                project_id=task.project_id,
                task_id=task.id,
                claim_id=claim.id,
                text=claim.text,
                status=status,
                details={"claim_kind": proposed.kind},
            )
        )
    for model, values in (
        (Assumption, extraction.assumptions),
        (Risk, extraction.risks),
        (Opportunity, extraction.opportunities),
    ):
        for value in values:
            session.add(
                model(project_id=task.project_id, text=value, provenance={"task_id": str(task.id)})
            )
    for question in extraction.unresolved_questions:
        await session.execute(
            insert(ResearchQuestion)
            .values(
                project_id=task.project_id,
                text=question,
                canonical_key=canonical_key(question),
                status="unresolved",
                provenance={"task_id": str(task.id)},
            )
            .on_conflict_do_nothing(index_elements=["project_id", "canonical_key"])
        )
        question_record = await session.scalar(
            select(ResearchQuestion)
            .where(
                ResearchQuestion.project_id == task.project_id,
                ResearchQuestion.canonical_key == canonical_key(question),
            )
            .with_for_update()
        )
        assert question_record
        origins = set(question_record.provenance.get("task_ids", []))
        if question_record.provenance.get("task_id"):
            origins.add(question_record.provenance["task_id"])
        question_record.provenance = {
            **question_record.provenance,
            "task_ids": sorted(origins | {str(task.id)}),
        }
    await session.flush()
    return evidence_records
