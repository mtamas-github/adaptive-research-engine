"""Length-preserving PostgreSQL-safe text; raw source bytes are never rewritten."""

from __future__ import annotations

import hashlib
import io
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from research_engine.services.html_document import Anchor

TEXT_TRANSFORM = "postgres-text-v1:nul-to-replacement-character"


def normalize_text(text: str) -> tuple[str, dict[str, Any]]:
    normalized = text.replace("\x00", "\ufffd")
    return normalized, {
        "transform": TEXT_TRANSFORM,
        "original_extracted_text_sha256": hashlib.sha256(text.encode()).hexdigest(),
        "normalized_text_sha256": hashlib.sha256(normalized.encode()).hexdigest(),
        "replacement_count": text.count("\x00"),
        "offset_basis": "Unicode code points; length and offsets preserved",
    }


def reject_nul(value: Any) -> None:
    """Do not silently alter claims or source identifiers after evidence validation."""
    if isinstance(value, str) and "\x00" in value:
        raise ValueError("Structured output contains PostgreSQL-incompatible U+0000")
    if isinstance(value, dict):
        for key, child in value.items():
            reject_nul(key)
            reject_nul(child)
    elif isinstance(value, list):
        for child in value:
            reject_nul(child)


class DocumentProcessingError(ValueError):
    """Only content-local parser failures, never storage or provenance failures."""

    def __init__(self, stage: str, error: Exception):
        self.diagnostics = {"stage": stage, "error_type": type(error).__name__}
        super().__init__(f"Document {stage} failed: {type(error).__name__}")


class ProvenanceViolation(ValueError):
    """An immutable research input changed; recovery must stop."""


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


@dataclass(frozen=True)
class SourceText:
    """Extracted text of one fetched document, with what was learned while reading it.

    ``structure`` and ``decoding`` are recorded on the document version;
    ``extraction`` names the text method when it differs from the original one, so
    the same bytes read a new way become a new document version.
    """

    text: str
    notes: list[str] = field(default_factory=list)
    title: str | None = None
    publisher: str | None = None
    decoding: dict[str, Any] | None = None
    structure: dict[str, Any] | None = None
    extraction: str | None = None
    links: tuple[Anchor, ...] = ()
    base_href: str | None = None


def read_document(raw: bytes, content_type: str | None, max_pdf_pages: int) -> SourceText:
    """PDF pages as before; HTML decoded by its declared encoding, with its structure."""
    from research_engine.services.html_document import (
        STRUCTURE_METHOD,
        decode,
        looks_like_html,
        parse_html,
    )

    if raw.startswith(b"%PDF"):
        text, notes = document_text(raw, max_pdf_pages)
        return SourceText(text, notes, links=text_links(text))
    if looks_like_html(raw, content_type):
        page = parse_html(raw, content_type)
        return SourceText(
            page.text,
            title=page.title,
            publisher=page.publisher,
            decoding=page.decoding.record(),
            structure=page.structure(),
            extraction=STRUCTURE_METHOD,
            links=page.links,
            base_href=page.base_href,
        )
    text, decoding = decode(raw, content_type)
    return SourceText(
        text, decoding=decoding.record(), extraction="decoded-text-v1", links=text_links(text)
    )


_URL = re.compile(r"https?://[^\s<>\"'()\[\]{}|\\^`]+")


def text_links(text: str) -> tuple[Anchor, ...]:
    """Absolute URLs written in plain text; the URL is its own anchor text."""
    from research_engine.services.html_document import Anchor

    found = []
    for match in _URL.finditer(text):
        url = match.group().rstrip(".,;:!?")
        found.append(Anchor(url, match.start(), match.start() + len(url)))
    return tuple(found)
