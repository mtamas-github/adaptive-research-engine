"""The research loop (plan §3.2). Stub until phase 3."""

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
    """Run or resume one factual investigation. Passing an existing ``run_id`` resumes it.

    ``brief.limits.max_rounds == 0`` writes a report from retained knowledge only.
    """
    raise NotImplementedError("Pipeline loop is implemented in phase 3")
