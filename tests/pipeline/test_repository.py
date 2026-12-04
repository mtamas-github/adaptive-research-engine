"""Run lifecycle in the repository: new, resumed, refused, finished (plan §4.1)."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from research_engine.db.models import ResearchRun
from research_engine.pipeline.brief import Mode
from research_engine.pipeline.errors import ConfigError
from research_engine.pipeline.repository import Repository

pytestmark = pytest.mark.integration


async def test_a_new_run_with_a_chosen_id_is_created_then_resumed(harness):
    repo, run_id = Repository(harness.database), uuid.uuid4()

    first = await repo.open(harness.brief(), run_id)
    resumed = await repo.open(harness.brief(), run_id)

    assert first.run_id == resumed.run_id == run_id
    assert not resumed.finished and resumed.round == 0


async def test_resume_with_a_changed_brief_or_mode_is_refused(harness):
    repo = Repository(harness.database)
    run = await repo.open(harness.brief())

    with pytest.raises(ConfigError):
        await repo.open(harness.brief(mode=Mode.RETAINED_ONLY), run.run_id)
    with pytest.raises(ConfigError):
        await repo.open(harness.brief(max_rounds=2), run.run_id)


async def test_a_run_id_from_another_project_is_refused(harness, other_project):
    repo = Repository(harness.database)
    run = await repo.open(harness.brief())

    with pytest.raises(ConfigError):
        await repo.open(harness.brief(project=other_project), run.run_id)


async def test_a_finished_run_returns_its_stored_outcome(harness):
    repo = Repository(harness.database)
    run = await repo.open(harness.brief())
    await repo.finish(run, "answered", {"stop": "answered"}, active_seconds=12.5)

    again = await repo.open(harness.brief(), run.run_id)

    assert again.finished and again.outcome == {"stop": "answered"}
    assert again.active_seconds == 12.5


async def test_a_new_run_supersedes_an_unfinished_one(harness):
    repo = Repository(harness.database)
    abandoned = await repo.open(harness.brief())

    current = await repo.open(harness.brief())

    async with harness.database.transaction() as session:
        old = await session.get(ResearchRun, abandoned.run_id)
        active = (
            await session.scalars(
                select(ResearchRun.id).where(
                    ResearchRun.project_id == harness.project.id,
                    ResearchRun.status == "running",
                )
            )
        ).all()
    assert old is not None and (old.status, old.stop_reason) == ("cancelled", "superseded")
    assert list(active) == [current.run_id]
    with pytest.raises(ConfigError):
        await repo.open(harness.brief(), abandoned.run_id)
