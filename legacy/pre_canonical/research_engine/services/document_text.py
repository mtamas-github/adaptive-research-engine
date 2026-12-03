"""Length-preserving PostgreSQL-safe text; raw source bytes are never rewritten."""

from __future__ import annotations

import hashlib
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
