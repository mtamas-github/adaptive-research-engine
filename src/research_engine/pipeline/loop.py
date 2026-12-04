"""The research loop (plan §4.4). Stub until phase 3."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from research_engine.config import ModelProfile
from research_engine.db.session import Database
from research_engine.pipeline.boundary import FetchPort, ModelPort, Role, SearchPort
from research_engine.pipeline.brief import Brief
from research_engine.pipeline.outcome import RunOutcome


@dataclass(frozen=True)
class Deps:
    db: Database
    storage_dir: Path
    profiles: Mapping[Role, ModelProfile]
    model: ModelPort
    search: SearchPort
    fetch: FetchPort
    search_usd_per_credit: float = 0.008


async def run(brief: Brief, deps: Deps, *, run_id: uuid.UUID | None = None) -> RunOutcome:
    """Run or resume one factual investigation.

    - ``run_id=None`` starts a new run from the project's admissible knowledge.
    - An existing ``run_id`` resumes it; the brief fingerprint (including the mode)
      must match, otherwise ``ConfigError``. A finished run returns its stored
      outcome without any dispatch.
    - ``brief.mode`` decides which actions are permitted (``Mode.permits``).
    - The outcome is persisted before the writer runs; the report is written from
      the reloaded corpus. Only ``IntegrityViolation`` opens a review.
    """
    raise NotImplementedError("Pipeline loop is implemented in phase 3")
