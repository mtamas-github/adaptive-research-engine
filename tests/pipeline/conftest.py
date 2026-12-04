"""Fixtures for pipeline scenarios. Helpers live in pipeline_harness.py."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from pipeline_harness import Harness
from sqlalchemy import delete

from research_engine.db.models import Base, ResearchProject
from research_engine.db.session import Database


@pytest.fixture
def harness(database: Database, project: ResearchProject, tmp_path: Path) -> Harness:
    return Harness(database, project, tmp_path / "projects")


@pytest.fixture
async def other_project(database: Database) -> AsyncIterator[ResearchProject]:
    """A second synthetic project for isolation scenarios, removed afterwards."""
    async with database.transaction() as session:
        other = ResearchProject(name=f"test-{uuid.uuid4()}", description="Synthetic test only")
        session.add(other)
        await session.flush()
    yield other
    async with database.transaction() as session:
        for table in reversed(Base.metadata.sorted_tables):
            if "project_id" in table.c:
                await session.execute(delete(table).where(table.c.project_id == other.id))
        await session.execute(delete(ResearchProject).where(ResearchProject.id == other.id))
