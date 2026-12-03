"""Immutable, content-addressed storage, separate for originals and generated artifacts."""

from __future__ import annotations

import hashlib
import os
import tempfile
import uuid
from pathlib import Path


class DocumentStore:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()

    def put(self, project_id: uuid.UUID, content: bytes) -> tuple[str, str]:
        digest = hashlib.sha256(content).hexdigest()
        destination = self.root / str(project_id) / digest[:2] / digest
        destination.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(prefix=".pending-", dir=destination.parent)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.link(temporary, destination)
            except FileExistsError:
                if hashlib.sha256(destination.read_bytes()).hexdigest() != digest:
                    raise ValueError("Stored document failed integrity check") from None
        finally:
            os.unlink(temporary)
        return digest, str(destination)

    def read(self, project_id: uuid.UUID, location: str, expected_hash: str) -> bytes:
        file = Path(location).resolve()
        if not file.is_relative_to(self.root / str(project_id)):
            raise ValueError("Document outside project storage")
        content = file.read_bytes()
        if hashlib.sha256(content).hexdigest() != expected_hash:
            raise ValueError("Document hash mismatch")
        return content
