"""Copy exact retained document versions into a new, isolated project. No fetch, no model call.

    uv run python scripts/copy_retained_versions.py --database-url URL \
        --source-project UUID --name "Validation ..." --document UUID [--document UUID ...]

For validating corrections on source material a project already holds, without
retrieving anything again and without touching the source project:

- each named acquisition document (a version) must belong to the source project
  and must not be quarantined;
- its source, version descriptor and passages are copied with the same text,
  offsets, locators, content hashes, retention decisions, decoding, structure and
  titles as read. A retained original, if any, is copied byte for byte into the new
  project's store and checked against its hash;
- run tags and extraction marks belong to the source project and are not copied;
  each copy records what it was copied from (``copied_from``: project, record id and
  originating run);
- nothing else is copied: no claims, evidence, verdicts, assessments, reports,
  dispatches or usage.

Only a database marked ``are:disposable-test-database`` is written.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import select

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from replay_m3 import require_disposable  # noqa: E402

from research_engine.config import Settings  # noqa: E402
from research_engine.db.models import (  # noqa: E402
    AcquisitionDocument,
    ResearchProject,
    Source,
    SourceDocument,
    SourcePassage,
)
from research_engine.db.session import Database  # noqa: E402
from research_engine.pipeline.corpus import Corpus, digest  # noqa: E402

RUN_TAGS = ("run_id", "investigation")
EXTRACTION_MARKS = ("extracted_for", "extraction_skipped")
SOURCE_FIELDS = (
    "original_url",
    "canonical_url",
    "title",
    "publisher",
    "published_at",
    "effective_at",
    "retrieved_at",
    "jurisdiction",
    "category",
    "retrieval_status",
    "license_constraints",
)


def origin(project: uuid.UUID, record: uuid.UUID, provenance: dict[str, Any]) -> dict[str, Any]:
    return {
        "project_id": str(project),
        "id": str(record),
        **{k: provenance[k] for k in RUN_TAGS if k in provenance},
    }


def without(provenance: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    return {k: v for k, v in provenance.items() if k not in keys}


async def copy(
    db: Database,
    corpus: Corpus,
    source_project: uuid.UUID,
    name: str,
    description: str,
    documents: list[uuid.UUID],
) -> dict[str, Any]:
    inventory = []
    async with db.transaction() as session:
        project = ResearchProject(name=name, description=description)
        session.add(project)
        await session.flush()
        copied_sources: dict[uuid.UUID, Source] = {}
        for document_id in documents:
            document = await session.get(AcquisitionDocument, document_id)
            if document is None or document.project_id != source_project:
                raise SystemExit(f"Document {document_id} is not in project {source_project}")
            if "quarantined" in document.provenance:
                raise SystemExit(f"Document {document_id} is quarantined")
            source = await session.get(Source, document.source_id)
            assert source is not None
            if source.id in copied_sources:
                raise SystemExit(f"Two versions of {source.canonical_url} were named")
            new_source = Source(
                project_id=project.id,
                **{field: getattr(source, field) for field in SOURCE_FIELDS},
                provenance={
                    **source.provenance,
                    "copied_from": origin(source_project, source.id, source.provenance),
                },
            )
            session.add(new_source)
            await session.flush()
            copied_sources[source.id] = new_source

            original_id = None
            if document.original_document_id is not None:
                original = await session.get(SourceDocument, document.original_document_id)
                assert original is not None
                raw = await asyncio.to_thread(Path(original.location).read_bytes)
                if digest(raw) != original.content_hash:
                    raise SystemExit(f"Original of {document_id} fails its hash check")
                content_hash, location = corpus._store_bytes(project.id, raw)
                new_original = SourceDocument(
                    project_id=project.id,
                    source_id=new_source.id,
                    content_hash=content_hash,
                    location=location,
                    media_type=original.media_type,
                    byte_size=original.byte_size,
                    provenance={"copied_from": origin(source_project, original.id, {})},
                )
                session.add(new_original)
                await session.flush()
                new_source.content_hash, new_source.document_location = content_hash, location
                original_id = new_original.id

            new_document = AcquisitionDocument(
                project_id=project.id,
                source_id=new_source.id,
                original_document_id=original_id,
                raw_content_hash=document.raw_content_hash,
                text_hash=document.text_hash,
                policy_hash=document.policy_hash,
                byte_size=document.byte_size,
                retrieved_at=document.retrieved_at,
                provenance={
                    **without(document.provenance, RUN_TAGS),
                    "copied_from": origin(source_project, document.id, document.provenance),
                },
            )
            session.add(new_document)
            await session.flush()

            passages = list(
                await session.scalars(
                    select(SourcePassage)
                    .where(SourcePassage.acquisition_document_id == document.id)
                    .order_by(SourcePassage.start_offset)
                )
            )
            for passage in passages:
                if passage.text is not None and digest(passage.text) != passage.content_hash:
                    raise SystemExit(f"Passage {passage.id} fails its hash check")
                session.add(
                    SourcePassage(
                        project_id=project.id,
                        source_id=new_source.id,
                        acquisition_document_id=new_document.id,
                        content_hash=passage.content_hash,
                        text=passage.text,
                        locator=passage.locator,
                        start_offset=passage.start_offset,
                        end_offset=passage.end_offset,
                        provenance={
                            **without(passage.provenance, EXTRACTION_MARKS + RUN_TAGS),
                            "copied_from": origin(source_project, passage.id, passage.provenance),
                        },
                    )
                )
            inventory.append(
                {
                    "url": source.canonical_url,
                    "source_document_id": str(document.id),
                    "copied_document_id": str(new_document.id),
                    "text_method": document.provenance.get("text_method"),
                    "passages": len(passages),
                    "withheld": sum(p.text is None for p in passages),
                    "characters": sum(len(p.text or "") for p in passages),
                }
            )
        await session.flush()
        return {"project_id": str(project.id), "name": name, "documents": inventory}


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--source-project", required=True, type=uuid.UUID)
    parser.add_argument("--name", required=True)
    parser.add_argument("--description", default="")
    parser.add_argument("--document", action="append", required=True, type=uuid.UUID)
    args = parser.parse_args()
    db = Database(args.database_url)
    try:
        await require_disposable(db)
        corpus = Corpus(db, Settings().storage_dir)
        result = await copy(
            db, corpus, args.source_project, args.name, args.description, args.document
        )
    finally:
        await db.close()
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
