"""Length-preserving PostgreSQL-safe text; raw source bytes are never rewritten."""

from __future__ import annotations

import hashlib
import io
from typing import Any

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
