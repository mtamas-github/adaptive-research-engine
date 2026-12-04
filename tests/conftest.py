from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from sqlalchemy import delete, text

from research_engine.config import Configuration, ModelProfile, Settings
from research_engine.db.models import Base, ResearchProject
from research_engine.db.session import Database

# Set only by `make test-db` on a database it created as disposable. Tests refuse any
# database without it, so a mistyped URL can never write to production or archives.
TEST_DATABASE_MARKER = "are:disposable-test-database"


@pytest.fixture
async def database() -> AsyncIterator[Database]:
    url = os.getenv("ARE_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set ARE_TEST_DATABASE_URL to enable PostgreSQL integration tests")
    db = Database(url)
    async with db.engine.connect() as connection:
        marker = await connection.scalar(
            text(
                "SELECT shobj_description(oid, 'pg_database') FROM pg_database "
                "WHERE datname = current_database()"
            )
        )
    name = db.engine.url.database or ""
    # Existing opt-in: an explicitly named offline clone for historical M3 replay tests.
    offline_clone = name.startswith("m3_offline_") and os.getenv("ARE_M3_OFFLINE_CLONE") == name
    if marker != TEST_DATABASE_MARKER and not offline_clone:
        await db.close()
        pytest.fail(
            f"ARE_TEST_DATABASE_URL does not name a database marked {TEST_DATABASE_MARKER!r}; "
            "create it with `make test-db`"
        )
    yield db
    await db.close()


@pytest.fixture
async def project(database: Database) -> AsyncIterator[ResearchProject]:
    async with database.transaction() as session:
        project = ResearchProject(name=f"test-{uuid.uuid4()}", description="Synthetic test only")
        session.add(project)
        await session.flush()
    yield project
    async with database.transaction() as session:
        for table in reversed(Base.metadata.sorted_tables):
            if "project_id" in table.c:
                await session.execute(delete(table).where(table.c.project_id == project.id))
        await session.execute(delete(ResearchProject).where(ResearchProject.id == project.id))


@pytest.fixture
async def settings(database: Database, tmp_path: Path) -> Settings:
    checkpoint_url = (
        database.engine.url.render_as_string(hide_password=False).replace(
            "postgresql+asyncpg:", "postgresql:"
        )
        + "?options=-csearch_path%3Dcheckpoints"
    )
    async with AsyncPostgresSaver.from_conn_string(checkpoint_url) as saver:
        await saver.setup()
    return Settings(
        database_url=database.engine.url.render_as_string(hide_password=False),
        checkpoint_url=checkpoint_url,
        storage_dir=tmp_path / "documents",
        artifact_dir=tmp_path / "artifacts",
    )


@pytest.fixture
def config() -> Configuration:
    config = Configuration()
    config.models["fixture"] = ModelProfile(
        provider="openai",
        model="fictional-offline",
        api_key_env="OFFLINE_UNUSED",
        input_per_million=0.1,
        output_per_million=0.5,
        max_output_tokens=4096,
        timeout=30,
    )
    config.agents = {
        role: "fixture"
        for role in [
            "director",
            "synthesis",
            "verifier",
            "critic",
            "acquisition_planner",
            "acquisition_extractor",
            "acquisition_coverage",
        ]
    }
    config.workflow.require_human_review = False
    config.limits.max_waves = 6
    return config
