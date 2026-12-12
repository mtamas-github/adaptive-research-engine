"""`run cancel` closes an unfinished pipeline run; a finished run cannot be cancelled."""

from __future__ import annotations

import asyncio

from sqlalchemy import select
from typer.testing import CliRunner

from research_engine.cli import app
from research_engine.db.models import AuditEvent, ResearchRun


async def test_cancel_closes_an_unfinished_run_once(database, project):
    async with database.transaction() as session:
        run = ResearchRun(project_id=project.id, status="running", config_hash="0" * 64)
        session.add(run)
        await session.flush()
        run_id = run.id
    env = {"ARE_DATABASE_URL": database.engine.url.render_as_string(hide_password=False)}

    def cancel():
        return CliRunner().invoke(app, ["run", "cancel", str(run_id)], env=env)

    first = await asyncio.to_thread(cancel)
    assert first.exit_code == 0, first.stdout
    async with database.transaction() as session:
        row = await session.get(ResearchRun, run_id)
        assert (row.status, row.stop_reason) == ("cancelled", "human_cancelled")
        assert row.ended_at is not None
        events = await session.scalars(select(AuditEvent.event).where(AuditEvent.run_id == run_id))
        assert list(events) == ["run_cancelled"]
    again = await asyncio.to_thread(cancel)
    assert again.exit_code == 2 and "not active" in again.stdout
