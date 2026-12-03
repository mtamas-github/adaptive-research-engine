"""Immutable source versions and permission-aware passages; no model in the text path."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import uuid
from types import SimpleNamespace
from typing import Any

from sqlalchemy import select

from research_engine.acquisition_config import AcquisitionConfig, SourcePermission
from research_engine.agents.acquisition import FetchReceipt, SourceExtraction
from research_engine.db.models import (
    AcquisitionDocument,
    Claim,
    Evidence,
    Finding,
    ResearchQuestion,
    SourceDocument,
    SourcePassage,
)
from research_engine.services.document_text import (
    TEXT_TRANSFORM,
    DocumentProcessingError,
    normalize_text,
    reject_nul,
)
from research_engine.services.knowledge import passage_present, persist_source
from research_engine.services.source_authority import document_authority
from research_engine.services.tasks import canonical_key, canonical_text
from research_engine.workers.base import RetrievedSource


def digest(value: str | bytes) -> str:
    return hashlib.sha256(value.encode() if isinstance(value, str) else value).hexdigest()


def document_text(raw: bytes, max_pdf_pages: int) -> tuple[str, list[str]]:
    if raw.startswith(b"%PDF"):
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(raw))
        pages: list[str] = []
        for i, page in enumerate(reader.pages):
            if i >= max_pdf_pages:
                return "\n".join(pages), [f"unprocessed_pdf_pages:{len(reader.pages) - i}"]
            pages.append(f"\n[Page {i + 1}]\n" + (page.extract_text() or ""))
        return "\n".join(pages), []
    from research_engine.services.retrieval import extract_text

    return extract_text(raw, normalize=False), []


def segments(text: str, size: int) -> list[tuple[int, int, str]]:
    """Cover every character. No prefix clipping, hidden sampling or overlap duplication."""
    result = []
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            cut = text.rfind("\n", start + size // 2, end)
            if cut > start:
                end = cut + 1
        result.append((start, end, text[start:end]))
        start = end
    return result


async def save_document(
    engine: Any,
    project_id: uuid.UUID,
    url: str,
    title: str,
    raw: bytes,
    config: AcquisitionConfig,
    *,
    origin: str = "external",
    provenance: dict[str, Any] | None = None,
) -> FetchReceipt:
    permission = (
        config.permission_for(url, (provenance or {}).get("declared_license_urls", []))
        if origin == "external"
        else SourcePermission(
            domain="documents.invalid",
            full_document=True,
            passages=True,
            permission_basis="User-imported project document; unverified background",
            authority="unknown",
        )
    )
    policy_hash = digest(
        json.dumps(
            {
                "permission": permission.model_dump() if permission else None,
                "passage_chars": config.passage_chars,
                "max_pdf_pages": config.max_pdf_pages,
                "text_transform": TEXT_TRANSFORM,
            },
            sort_keys=True,
        )
    )
    trusted = bool(
        permission
        and permission.review_status == "trusted"
        and permission.access
        and permission.processing
    )
    processing_error: DocumentProcessingError | None = None
    if trusted:
        from pypdf.errors import PyPdfError

        try:
            text, limitations = await asyncio.to_thread(document_text, raw, config.max_pdf_pages)
        except (PyPdfError, ValueError) as exc:
            processing_error = DocumentProcessingError("parsing", exc)
            text, limitations = "", [str(processing_error)]
    else:
        text, limitations = (
            "",
            ["Processing/retention permission unresolved; original body not parsed"],
        )

    original_text = text
    text, transformation = normalize_text(text)
    identity: dict[str, Any] = {}
    policy_scope_hold: dict[str, Any] = {}
    if trusted and permission and origin == "external":
        temporary_id = uuid.uuid4()
        identity = document_authority(
            SimpleNamespace(
                canonical_url=url, title=title, provenance={"authority": permission.authority}
            ),
            SimpleNamespace(
                id=temporary_id,
                provenance={"origin": origin, "permission": permission.model_dump(mode="json")},
            ),
            [SimpleNamespace(acquisition_document_id=temporary_id, text=text, start_offset=0)],
        )
        if identity["policy_scope_review_required"]:
            policy_scope_hold = {
                "reason": identity.get("policy_scope_reason"),
                "document_authorship": identity["document_authorship"],
            }
            trusted = False
            text = ""
            limitations.append(str(policy_scope_hold["reason"]))
    if (
        trusted
        and permission
        and any(marker.casefold() in text.casefold() for marker in permission.restriction_markers)
    ):
        trusted = False
        text = ""
        limitations.append(
            "Document-specific restriction found; processing/retention held for review"
        )
    if not text.strip():
        limitations.append("No extractable original text")
    async with engine.db.transaction() as session:
        source = await persist_source(
            session,
            project_id,
            RetrievedSource(
                url=url,
                title=title,
                preservation_permitted=bool(trusted and permission and permission.full_document),
            ),
            raw,
            engine.documents,
        )
        source.provenance = {
            **source.provenance,
            "source_permission": permission.model_dump(mode="json") if permission else None,
            "origin": origin,
            "authority": permission.authority if permission else "unknown",
            "independence_group": permission.independence_group if permission else None,
            "independence_status": "policy_identified"
            if permission and permission.independence_group
            else "unassessed",
            "document_identity": identity,
            "policy_scope_hold": policy_scope_hold,
            **(provenance or {}),
        }
        existing = await session.scalar(
            select(AcquisitionDocument).where(
                AcquisitionDocument.source_id == source.id,
                AcquisitionDocument.raw_content_hash == digest(raw),
                AcquisitionDocument.policy_hash == policy_hash,
            )
        )
        if existing:
            passages = list(
                await session.scalars(
                    select(SourcePassage)
                    .where(SourcePassage.acquisition_document_id == existing.id)
                    .order_by(SourcePassage.start_offset)
                )
            )
            return FetchReceipt(
                source_id=str(source.id),
                document_id=str(existing.id),
                passage_ids=[str(p.id) for p in passages],
                status="inaccessible"
                if existing.provenance.get("processing_error") or policy_scope_hold
                else "retrieved",
                reason=policy_scope_hold.get("reason")
                or existing.provenance.get("processing_error", {}).get("reason", ""),
                diagnostics={
                    **existing.provenance.get("processing_error", {}).get("diagnostics", {}),
                    **({"policy_scope_hold": policy_scope_hold} if policy_scope_hold else {}),
                },
                raw_content_hash=digest(raw),
                limitations=existing.provenance.get("limitations", []),
            )
        original = (
            await session.scalar(
                select(SourceDocument).where(
                    SourceDocument.source_id == source.id,
                    SourceDocument.content_hash == digest(raw),
                )
            )
            if trusted and permission and permission.full_document
            else None
        )
        if not permission:
            limitations.append("Retention permission unknown; original and passages withheld")
        elif not permission.full_document:
            limitations.append(
                "Full original not retained; only explicitly permitted passages survive recovery"
            )
        document = AcquisitionDocument(
            project_id=project_id,
            source_id=source.id,
            original_document_id=original.id if original else None,
            raw_content_hash=digest(raw),
            text_hash=digest(text),
            policy_hash=policy_hash,
            byte_size=len(raw),
            provenance={
                "permission": permission.model_dump() if permission else None,
                "limitations": limitations,
                "origin": origin,
                "text_normalization": transformation,
                "document_identity": identity,
                "policy_scope_hold": policy_scope_hold,
                "processing_error": {
                    "reason": str(processing_error),
                    "diagnostics": processing_error.diagnostics,
                }
                if processing_error
                else {},
                **(provenance or {}),
            },
        )
        session.add(document)
        await session.flush()
        allowed = (
            len(text)
            if trusted and permission and permission.full_document
            else permission.max_passage_chars
            if trusted and permission and permission.passages
            else 0
        )
        passage_ids = []
        withheld = 0
        for start, end, chunk in segments(text, config.passage_chars):
            retain = allowed >= len(chunk)
            if retain:
                allowed -= len(chunk)
            else:
                withheld += 1
            passage = SourcePassage(
                project_id=project_id,
                source_id=source.id,
                acquisition_document_id=document.id,
                content_hash=digest(chunk),
                text=chunk if retain else None,
                locator=f"characters {start}:{end}",
                start_offset=start,
                end_offset=end,
                provenance={
                    "origin": origin,
                    "retention": "permitted" if retain else "withheld",
                    "document_hash": digest(raw),
                    "text_transform": TEXT_TRANSFORM,
                    "original_extracted_passage_hash": digest(original_text[start:end]),
                    "replaced_nul_offsets": [
                        i for i, ch in enumerate(original_text[start:end]) if ch == "\x00"
                    ],
                },
            )
            session.add(passage)
            await session.flush()
            passage_ids.append(str(passage.id))
        if withheld:
            limitations.append(f"material_passages_withheld:{withheld}")
            document.provenance = {**document.provenance, "limitations": limitations}
        return FetchReceipt(
            source_id=str(source.id),
            document_id=str(document.id),
            passage_ids=passage_ids,
            status="inaccessible" if processing_error or policy_scope_hold else "retrieved",
            reason=str(processing_error)
            if processing_error
            else policy_scope_hold.get("reason", ""),
            diagnostics={
                **(processing_error.diagnostics if processing_error else {}),
                **({"policy_scope_hold": policy_scope_hold} if policy_scope_hold else {}),
            },
            raw_content_hash=digest(raw),
            limitations=limitations,
        )


def validate_batch(
    extraction: SourceExtraction, allowed: dict[str, SourcePassage], requirements: set[str]
) -> None:
    reject_nul(extraction.model_dump(mode="json"))
    # Validate the entire response before any inserts; unknown references never become evidence.
    if set(extraction.processed_passage_ids) != set(allowed):
        raise ValueError("Extraction omitted or invented passage IDs; batch remains unprocessed")
    if {a.passage_id for a in extraction.passage_assessments} != set(allowed):
        raise ValueError("Extraction omitted passage language/material assessments")
    for candidate in extraction.claims:
        if not set(candidate.requirement_ids) <= requirements:
            raise ValueError("Unknown evidence requirement")
        for ref in candidate.references:
            p = allowed.get(ref.passage_id)
            if (
                not p
                or ref.source_id != str(p.source_id)
                or ref.document_id != str(p.acquisition_document_id)
            ):
                raise ValueError("Unknown source/document/passage reference")
            if (
                not p.text
                or digest(p.text) != p.content_hash
                or not passage_present(ref.excerpt, p.text)
            ):
                raise ValueError("Evidence excerpt is not an exact retained original passage")


async def persist_batch(
    engine: Any,
    project_id: uuid.UUID,
    run_id: uuid.UUID,
    task_id: uuid.UUID,
    extraction: SourceExtraction,
    allowed: dict[str, SourcePassage],
    requirements: set[str],
) -> list[str]:
    validate_batch(extraction, allowed, requirements)
    result = []
    async with engine.db.transaction() as session:
        for assessment in extraction.passage_assessments:
            row = await session.get(SourcePassage, uuid.UUID(assessment.passage_id))
            assert row
            row.provenance = {**row.provenance, "processing_assessment": assessment.model_dump()}
        for proposal in extraction.claims:
            key = digest(
                json.dumps(
                    {
                        "text": canonical_text(proposal.text),
                        "jurisdiction": proposal.jurisdiction,
                        "period": proposal.time_period,
                        "units": proposal.units,
                        "denominator": proposal.denominator,
                        "kind": proposal.kind,
                    },
                    sort_keys=True,
                )
            )
            claim = await session.scalar(
                select(Claim).where(
                    Claim.project_id == project_id,
                    Claim.task_id == task_id,
                    Claim.provenance["acquisition_key"].astext == key,
                )
            )
            if not claim:
                claim = Claim(
                    project_id=project_id,
                    task_id=task_id,
                    text=proposal.text,
                    kind=proposal.kind,
                    jurisdiction=proposal.jurisdiction,
                    time_period=proposal.time_period,
                    units=proposal.units,
                    status="unsupported",
                    confidence_rationale="Awaiting independent original-passage verification",
                    provenance={
                        "acquisition_key": key,
                        "requirement_ids": proposal.requirement_ids,
                        "denominator": proposal.denominator,
                    },
                )
                session.add(claim)
                await session.flush()
                session.add(
                    Finding(
                        project_id=project_id,
                        task_id=task_id,
                        claim_id=claim.id,
                        text=claim.text,
                        status="unsupported",
                        details={"claim_kind": claim.kind},
                    )
                )
            else:
                claim.provenance = {
                    **claim.provenance,
                    "requirement_ids": sorted(
                        set(claim.provenance.get("requirement_ids", []))
                        | set(proposal.requirement_ids)
                    ),
                }
            for ref in proposal.references:
                p = allowed[ref.passage_id]
                doc = await session.get(AcquisitionDocument, p.acquisition_document_id)
                assert doc
                existing = await session.scalar(
                    select(Evidence).where(
                        Evidence.claim_id == claim.id,
                        Evidence.passage_id == p.id,
                        Evidence.excerpt == ref.excerpt,
                        Evidence.stance == ref.stance,
                    )
                )
                if existing:
                    result.append(str(existing.id))
                    continue
                e = Evidence(
                    project_id=project_id,
                    source_id=p.source_id,
                    document_id=doc.original_document_id,
                    passage_id=p.id,
                    claim_id=claim.id,
                    locator=p.locator,
                    excerpt=ref.excerpt,
                    stance=ref.stance,
                    verification_status="unsupported",
                    provenance={
                        "acquisition_document_id": str(doc.id),
                        "source_content_hash": doc.raw_content_hash,
                        "passage_content_hash": p.content_hash,
                        "verification_processing": "unprocessed",
                        "origin": doc.provenance.get("origin"),
                    },
                )
                session.add(e)
                await session.flush()
                result.append(str(e.id))
        for question in extraction.unresolved_questions:
            if not await session.scalar(
                select(ResearchQuestion.id).where(
                    ResearchQuestion.project_id == project_id,
                    ResearchQuestion.canonical_key == canonical_key(question),
                )
            ):
                session.add(
                    ResearchQuestion(
                        project_id=project_id,
                        text=question,
                        canonical_key=canonical_key(question),
                        status="unresolved",
                        provenance={
                            "task_id": str(task_id),
                            "run_id": str(run_id),
                            "source": "source-first extraction",
                        },
                    )
                )
    return result
