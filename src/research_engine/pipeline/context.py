"""Source context for extraction and verification (plan §4.2, corrections of 5 Dec 2026).

Two things are sent with each passage, kept apart from the passage text:

- **Document metadata**: canonical URL, title, publisher and document version, each
  with its basis. A title taken from a search result is labelled as such; metadata
  identifies the source and is never itself evidence.
- **Structural context**: the headings, table caption, column-heading rows and
  in-table section row that apply where the passage begins, when they lie before
  it in the same document version. Each item is an exact quotation of its own span,
  reconstructed from the retained passages that cover it, with their locators. It
  is never joined to the passage text, and an item that would need withheld text is
  left out.

Context needs a structure record on the document version (see
``services.html_document``). Documents retained before structure was recorded get
metadata only.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select

from research_engine.db.models import AcquisitionDocument, Source, SourcePassage
from research_engine.db.session import Database

MAX_ITEM_CHARS = 600
MAX_CONTEXT_CHARS = 1_200  # per passage, all items together


@dataclass(frozen=True)
class DocumentInfo:
    document_id: uuid.UUID
    url: str
    title: str
    title_basis: str  # document | search_result
    publisher: str | None
    version: str
    decoding: str
    replacement_characters: int

    def wire(self, ref: str) -> dict[str, Any]:
        return {
            "ref": ref,
            "url": self.url,
            "title": self.title,
            "title_basis": self.title_basis,
            "publisher": self.publisher,
            "publisher_basis": "document" if self.publisher else None,
            "version": self.version,
            "text_quality": {
                "decoding": self.decoding,
                "replacement_characters": self.replacement_characters,
            },
        }


@dataclass(frozen=True)
class ContextItem:
    document_id: uuid.UUID
    kind: str
    level: int
    start: int
    end: int
    text: str
    truncated: bool
    passages: tuple[tuple[uuid.UUID, str], ...]  # (passage id, locator) quoted from

    @property
    def key(self) -> tuple[uuid.UUID, int, int, str]:
        return (self.document_id, self.start, self.end, self.kind)

    @property
    def origin(self) -> str:
        return "; ".join(locator for _, locator in self.passages)

    def wire(self, ref: str, document_ref: str) -> dict[str, Any]:
        value: dict[str, Any] = {
            "ref": ref,
            "document": document_ref,
            "kind": self.kind,
            "origin": self.origin,
            "text": self.text,
        }
        if self.level:
            value["level"] = self.level
        if self.truncated:
            value["truncated"] = True
        return value

    def record(self) -> dict[str, Any]:
        """The reference kept with an evidence link or verdict."""
        return {
            "kind": self.kind,
            "acquisition_document_id": str(self.document_id),
            "start": self.start,
            "end": self.end,
            "passage_ids": [str(p) for p, _ in self.passages],
            "locators": [locator for _, locator in self.passages],
            "text_sha256": hashlib.sha256(self.text.encode()).hexdigest(),
            "truncated": self.truncated,
        }


@dataclass(frozen=True)
class _Passage:
    passage_id: uuid.UUID
    start: int
    end: int
    locator: str
    text: str | None


@dataclass
class SourceContext:
    """Metadata and context for a set of passages, ready to label in one request."""

    documents: dict[uuid.UUID, DocumentInfo] = field(default_factory=dict)
    passage_document: dict[uuid.UUID, uuid.UUID] = field(default_factory=dict)
    context: dict[uuid.UUID, tuple[ContextItem, ...]] = field(default_factory=dict)

    def wire(self, passage_ids: Sequence[uuid.UUID]) -> Labelled:
        """Request blocks for these passages: documents D1.., context C1.., deduplicated."""
        labelled = Labelled()
        for passage_id in passage_ids:
            document_id = self.passage_document.get(passage_id)
            if document_id is None:
                continue
            d_ref = labelled.documents.get(document_id)
            if d_ref is None:
                d_ref = labelled.documents[document_id] = f"D{len(labelled.documents) + 1}"
                labelled.blocks.append(self.documents[document_id].wire(d_ref))
            refs = []
            for item in self.context.get(passage_id, ()):
                c_ref = labelled.items.get(item.key)
                if c_ref is None:
                    c_ref = labelled.items[item.key] = f"C{len(labelled.items) + 1}"
                    labelled.context.append(item.wire(c_ref, d_ref))
                    labelled.by_ref[c_ref] = item
                refs.append(c_ref)
            labelled.passage_refs[passage_id] = (d_ref, refs)
        return labelled


@dataclass
class Labelled:
    documents: dict[uuid.UUID, str] = field(default_factory=dict)
    items: dict[tuple[uuid.UUID, int, int, str], str] = field(default_factory=dict)
    blocks: list[dict[str, Any]] = field(default_factory=list)
    context: list[dict[str, Any]] = field(default_factory=list)
    by_ref: dict[str, ContextItem] = field(default_factory=dict)
    passage_refs: dict[uuid.UUID, tuple[str, list[str]]] = field(default_factory=dict)

    def refs(self) -> dict[str, str]:
        return {
            **dict.fromkeys(self.documents.values(), "document"),
            **dict.fromkeys(self.by_ref, "context"),
        }


async def source_context(
    db: Database, project_id: uuid.UUID, passage_ids: Iterable[uuid.UUID]
) -> SourceContext:
    wanted = set(passage_ids)
    result = SourceContext()
    if not wanted:
        return result
    async with db.transaction() as session:
        owned = await session.execute(
            select(SourcePassage.id, SourcePassage.acquisition_document_id).where(
                SourcePassage.project_id == project_id, SourcePassage.id.in_(wanted)
            )
        )
        owners: dict[uuid.UUID, uuid.UUID] = {row[0]: row[1] for row in owned}
        document_ids = set(owners.values())
        documents = (
            await session.execute(
                select(AcquisitionDocument, Source)
                .join(Source, Source.id == AcquisitionDocument.source_id)
                .where(
                    AcquisitionDocument.project_id == project_id,
                    AcquisitionDocument.id.in_(document_ids),
                )
            )
        ).all()
        rows = (
            await session.execute(
                select(
                    SourcePassage.acquisition_document_id,
                    SourcePassage.id,
                    SourcePassage.start_offset,
                    SourcePassage.end_offset,
                    SourcePassage.locator,
                    SourcePassage.text,
                )
                .where(
                    SourcePassage.project_id == project_id,
                    SourcePassage.acquisition_document_id.in_(document_ids),
                )
                .order_by(SourcePassage.start_offset)
            )
        ).all()
    by_document: dict[uuid.UUID, list[_Passage]] = {}
    for document_id, *values in rows:
        by_document.setdefault(document_id, []).append(_Passage(*values))
    result.passage_document = owners
    for document, source in documents:
        passages = by_document.get(document.id, [])
        result.documents[document.id] = _info(document, source, passages)
        spans = (document.provenance.get("structure") or {}).get("spans") or []
        if not spans:
            continue
        for passage in passages:
            if passage.passage_id in wanted:
                result.context[passage.passage_id] = context_at(
                    document.id, spans, passage.start, passages
                )
    return result


def _info(document: AcquisitionDocument, source: Source, passages: list[_Passage]) -> DocumentInfo:
    metadata = document.provenance.get("document_metadata") or {}
    decoding = document.provenance.get("decoding")
    own = metadata.get("title")
    basis = "document" if own or source.provenance.get("title_basis") == "document" else None
    return DocumentInfo(
        document_id=document.id,
        url=source.canonical_url,
        title=own or source.title,
        title_basis=basis or "search_result",
        publisher=metadata.get("publisher"),
        version=f"{document.text_hash[:12]}, retrieved {document.retrieved_at.date().isoformat()}",
        decoding=(
            f"{decoding['encoding']} ({decoding['basis']})"
            + ("; degraded" if decoding.get("degraded") else "")
            if decoding
            else "not recorded"
        ),
        replacement_characters=sum((p.text or "").count("�") for p in passages),
    )


def context_at(
    document_id: uuid.UUID,
    spans: Sequence[dict[str, Any]],
    position: int,
    passages: Sequence[_Passage],
) -> tuple[ContextItem, ...]:
    """The structure in force at ``position`` that begins before it.

    - the heading outline: the latest heading of each level, a heading closing every
      deeper one;
    - inside a table: its caption, its column-heading rows, and the latest section
      row before the position. Only the table that contains the position counts, so
      headings of another table are never used.
    """
    before = [s for s in spans if s["start"] < position]
    outline: list[dict[str, Any]] = []
    for span in before:
        if span["kind"] == "heading":
            outline = [h for h in outline if h["level"] < span["level"]] + [span]
    chosen = list(outline)
    table = next(
        (s for s in reversed(before) if s["kind"] == "table" and s["start"] < position < s["end"]),
        None,
    )
    if table is not None:
        parts = [s for s in before if s.get("table") == table["table"] and s is not table]
        chosen += [s for s in parts if s["kind"] in {"table_caption", "table_header"}]
        sections = [s for s in parts if s["kind"] == "table_section"]
        chosen += sections[-1:]
    items: list[ContextItem] = []
    budget = MAX_CONTEXT_CHARS
    for span in chosen:
        item = _quote(document_id, span, passages, min(MAX_ITEM_CHARS, budget))
        if item is not None:
            items.append(item)
            budget -= len(item.text)
        if budget <= 0:
            break
    return tuple(items)


def _quote(
    document_id: uuid.UUID, span: dict[str, Any], passages: Sequence[_Passage], limit: int
) -> ContextItem | None:
    start, end = int(span["start"]), int(span["end"])
    covering = [p for p in passages if p.start < end and p.end > start]
    if not covering or any(p.text is None for p in covering):
        return None  # withheld text is never sent
    if any(a.end != b.start for a, b in zip(covering, covering[1:], strict=False)):
        return None
    joined = "".join(p.text or "" for p in covering)
    text = joined[start - covering[0].start : end - covering[0].start]
    truncated = len(text) > limit
    if limit <= 0:
        return None
    return ContextItem(
        document_id=document_id,
        kind=str(span["kind"]),
        level=int(span.get("level") or 0),
        start=start,
        end=end,
        text=text[:limit],
        truncated=truncated,
        passages=tuple((p.passage_id, p.locator) for p in covering),
    )
