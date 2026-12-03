"""Original-source checks and transactional persistence of extracted knowledge."""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from research_engine.contracts import RetrievedSource
from research_engine.db.models import (
    Source,
    SourceDocument,
)
from research_engine.services.document_text import normalize_text, reject_nul
from research_engine.services.documents import DocumentStore
from research_engine.services.retrieval import canonical_url


def passage_present(excerpt: str, original: str) -> bool:
    return bool(excerpt.strip()) and " ".join(excerpt.split()) in " ".join(original.split())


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
