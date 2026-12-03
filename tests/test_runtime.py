from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from fakes import SyntheticAgents

from research_engine.db.models import (
    AgentExecution,
    ResearchRun,
)
from research_engine.services.reviews import resolve_review
from research_engine.services.runtime import (
    ActiveRunClock,
    active_elapsed,
    interval_union_seconds,
    wall_elapsed,
)
from research_engine.workflow.engine import Engine


class FakeTime:
    def __init__(self):
        self.seconds = 0.0
        self.origin = datetime.now(UTC)

    def monotonic(self):
        return self.seconds

    def now(self):
        return self.origin + timedelta(seconds=self.seconds)

    def advance(self, seconds):
        self.seconds += seconds

    def clock(self, database, run_id, **kwargs):
        return ActiveRunClock(database, run_id, monotonic=self.monotonic, now=self.now, **kwargs)


def test_active_time_excludes_review_and_elapsed_time_remains_visible():
    now = datetime.now(UTC)
    run = ResearchRun(
        started_at=now - timedelta(hours=2), active_seconds=600, active_started_at=None
    )
    assert active_elapsed(run, now) == 600
    assert wall_elapsed(run, now) == 7200
    run.active_seconds = None
    assert active_elapsed(run, now) is None  # legacy unknown, never fabricated as zero


def test_legacy_parallel_operations_are_counted_as_wall_time_union():
    start = datetime.now(UTC)
    assert (
        interval_union_seconds(
            [
                (start, start + timedelta(seconds=10)),
                (start + timedelta(seconds=2), start + timedelta(seconds=12)),
                (start + timedelta(seconds=20), start + timedelta(seconds=25)),
            ]
        )
        == 17
    )


@pytest.mark.integration
async def test_clock_pauses_for_approval_and_resumes_after_restart(
    database, project, settings, config
):
    run = await Engine(database, settings, config, SyntheticAgents()).create_run(
        project.id, mode="synthetic"
    )
    time = FakeTime()
    clock = time.clock(database, run.id)
    await clock.start()
    time.advance(600)
    await clock.pause()
    time.advance(1800)
    async with database.transaction() as session:
        row = await session.get(ResearchRun, run.id)
        assert row.active_seconds == 600 and row.active_started_at is None
    # A different clock/process continues the persisted accumulated allowance.
    replacement = time.clock(database, run.id)
    await replacement.start()
    assert await replacement.elapsed() == 600
    time.advance(120)
    await replacement.pause()
    await replacement.pause()
    async with database.transaction() as session:
        row = await session.get(ResearchRun, run.id)
        assert row.active_seconds == 720 and row.active_started_at is None


@pytest.mark.integration
async def test_checkpoint_survives_abrupt_driver_loss_without_counting_offline_time(
    database, project, settings, config
):
    run = await Engine(database, settings, config, SyntheticAgents()).create_run(
        project.id, mode="synthetic"
    )
    async with database.transaction() as session:
        row = await session.get(ResearchRun, run.id)
        row.active_seconds = 600
        row.active_started_at = datetime.now(UTC) - timedelta(days=1)
    time = FakeTime()
    clock = time.clock(database, run.id)
    await clock.start()
    assert await clock.elapsed() == 605  # one conservative checkpoint tail, not 24 hours
    await clock.pause()
    async with database.transaction() as session:
        row = await session.get(ResearchRun, run.id)
        assert row.provenance["active_time_recovery"]["uncertain_tail_seconds"] == 5
        assert row.active_started_at is None


@pytest.mark.integration
async def test_heartbeat_checkpoints_long_operations_without_double_counting(
    database, project, settings, config
):
    run = await Engine(database, settings, config, SyntheticAgents()).create_run(
        project.id, mode="synthetic"
    )
    time = FakeTime()
    clock = time.clock(database, run.id, interval=0.01)
    await clock.start()
    try:
        time.advance(100)
        await asyncio.sleep(0.06)
        async with database.transaction() as session:
            row = await session.get(ResearchRun, run.id)
            assert row.active_seconds == 100
        await clock.checkpoint()
        assert await clock.elapsed() == 100
    finally:
        await clock.pause()


@pytest.mark.integration
async def test_legacy_resume_recovers_measured_work_but_excludes_review_gap(
    database, project, settings, config
):
    run = await Engine(database, settings, config, SyntheticAgents()).create_run(
        project.id, mode="synthetic"
    )
    time = FakeTime()
    async with database.transaction() as session:
        row = await session.get(ResearchRun, run.id)
        row.active_seconds = None
        for index, end in enumerate(
            [time.now() - timedelta(seconds=10), time.now() - timedelta(seconds=5)]
        ):
            session.add(
                AgentExecution(
                    project_id=project.id,
                    run_id=run.id,
                    operation_key=str(index),
                    agent="verifier",
                    status="completed",
                    duration_seconds=10,
                    created_at=end - timedelta(seconds=10),
                    updated_at=end,
                )
            )
    clock = time.clock(database, run.id)
    await clock.start()
    assert await clock.elapsed() == 15
    await clock.pause()


@pytest.mark.integration
async def test_rejecting_review_freezes_active_and_total_elapsed_time(
    database, project, settings, config
):
    from research_engine.db.models import HumanReview

    engine = Engine(database, settings, config, SyntheticAgents())
    run = await engine.create_run(project.id, mode="synthetic")
    time = FakeTime()
    clock = time.clock(database, run.id)
    await clock.start()
    time.advance(600)
    await clock.pause()
    async with database.transaction() as session:
        row = await session.get(ResearchRun, run.id)
        row.status = "review"
        review = HumanReview(
            project_id=project.id,
            run_id=run.id,
            review_key="synthetic-review",
            reason="Human decision",
            context={},
        )
        session.add(review)
        await session.flush()
        review_id = review.id
    time.advance(1800)
    await resolve_review(database, review_id, "rejected", note="Stop the synthetic investigation")
    async with database.transaction() as session:
        row = await session.get(ResearchRun, run.id)
        assert row.status == "cancelled" and row.ended_at is not None
        assert row.active_seconds == 600 and row.active_started_at is None
        elapsed = wall_elapsed(row, time.now())
        time.advance(36000)
        assert wall_elapsed(row, time.now()) == elapsed
