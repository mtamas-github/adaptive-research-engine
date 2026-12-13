"""Dashboard jobs and the worker, offline: boundary fakes through ``Deps`` only.

These prove the job lifecycle (submission, idempotency, cancellation, interruption,
sequences, plan drafting). They are not evidence of live model behaviour.
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from pathlib import Path

import pytest
from dashboard_support import approved_plan, authority, config, item, worker, workspace
from pipeline_fakes import ScriptedModel
from sqlalchemy import func, select, update

from research_engine.db.models import (
    AgentExecution,
    AuditEvent,
    ExecutionJob,
    ResearchPlan,
    ResearchProject,
    ResearchRun,
)
from research_engine.db.session import Database
from research_engine.pipeline.errors import ConfigError
from research_engine.workspace import jobs, plans
from research_engine.workspace.planning import DraftCriterion, DraftInvestigation, DraftPlan

pytestmark = pytest.mark.integration
ANCHOR = Path("config") / "brief.yaml"


async def job(database: Database, job_id: uuid.UUID) -> ExecutionJob:
    async with database.transaction() as session:
        row = await session.get(ExecutionJob, job_id)
        assert row is not None
        session.expunge(row)
        return row


async def submit_item(database: Database, plan_id: uuid.UUID, key: str, idem: str) -> uuid.UUID:
    cfg = config()
    async with database.transaction() as session:
        row = await jobs.submit_plan_item(session, plan_id, key, authority(cfg), cfg, ANCHOR, idem)
        await session.flush()
        return row.id


async def test_approval_dispatches_nothing_and_needs_no_authority(
    database: Database, project: ResearchProject
) -> None:
    cfg = config()
    plan_id = await approved_plan(database, project, cfg, item("alpha"))
    async with database.transaction() as session:
        plan = await session.get(ResearchPlan, plan_id)
        assert plan is not None and plan.status == "approved"
        assert plan.content["investigations"][0]["status"] == "approved"
        assert not await session.scalar(
            select(func.count()).where(AgentExecution.project_id == project.id)
        )
        assert not await session.scalar(
            select(func.count()).where(ExecutionJob.project_id == project.id)
        )
        assert await session.scalar(
            select(func.count()).where(
                AuditEvent.project_id == project.id, AuditEvent.event == "plan_approved"
            )
        )


async def test_submission_is_idempotent_and_refuses_a_second_job(
    database: Database, project: ResearchProject
) -> None:
    cfg = config()
    plan_id = await approved_plan(database, project, cfg, item("alpha"), item("beta"))
    first = await submit_item(database, plan_id, "alpha", "key-alpha-0001")
    assert await submit_item(database, plan_id, "alpha", "key-alpha-0001") == first
    with pytest.raises(ConfigError):
        await submit_item(database, plan_id, "alpha", "key-alpha-0002")
    with pytest.raises(ConfigError, match="already has a queued job"):
        await submit_item(database, plan_id, "beta", "key-beta-0001")


async def test_paid_authority_and_model_approval_are_required(
    database: Database, project: ResearchProject
) -> None:
    cfg = config()
    plan_id = await approved_plan(database, project, cfg, item("alpha"))
    async with database.transaction() as session:
        with pytest.raises(ConfigError, match="paid"):
            await jobs.submit_plan_item(
                session, plan_id, "alpha", {"allow_paid": False}, cfg, ANCHOR, "no-paid-0001"
            )


async def test_cancelling_a_queued_job_dispatches_nothing(
    database: Database, project: ResearchProject, tmp_path: Path
) -> None:
    cfg = config()
    plan_id = await approved_plan(database, project, cfg, item("alpha"))
    job_id = await submit_item(database, plan_id, "alpha", "cancel-queued-1")
    async with database.transaction() as session:
        await jobs.cancel(session, job_id)
    model = ScriptedModel({})
    assert await worker(database, cfg, tmp_path, model).step() is None
    assert (await job(database, job_id)).status == "cancelled"
    assert model.calls == []


async def test_worker_runs_a_job_through_the_pipeline(
    database: Database, project: ResearchProject, tmp_path: Path
) -> None:
    cfg = config()
    plan_id = await approved_plan(database, project, cfg, item("alpha"))
    job_id = await submit_item(database, plan_id, "alpha", "run-alpha-0001")
    ran = await worker(database, cfg, tmp_path).step()
    assert ran is not None and ran.id == job_id
    done = await job(database, job_id)
    assert done.status == "completed", done.error
    assert done.result["stop"]
    async with database.transaction() as session:
        run = await session.get(ResearchRun, done.run_id)
        assert run is not None and run.status in {"completed", "failed"}
        assert run.owner is None  # the worker released ownership
        plan = await session.get(ResearchPlan, plan_id)
        assert plan is not None
        row = await session.get(ResearchProject, project.id)
        assert row is not None
        states = await plans.item_states(session, plan, plans.workspace_of(row))
    assert states[0]["investigation_id"] is not None
    assert states[0]["job"] is None


async def test_cancel_requested_before_claim_stops_without_dispatch(
    database: Database, project: ResearchProject, tmp_path: Path
) -> None:
    cfg = config()
    plan_id = await approved_plan(database, project, cfg, item("alpha"))
    job_id = await submit_item(database, plan_id, "alpha", "cancel-early-01")
    async with database.transaction() as session:
        await session.execute(
            update(ExecutionJob).where(ExecutionJob.id == job_id).values(cancel_requested=True)
        )
    model = ScriptedModel({})
    await worker(database, cfg, tmp_path, model).step()
    assert (await job(database, job_id)).status == "cancelled"
    assert model.calls == []


async def test_a_vanished_worker_leaves_an_interrupted_job_that_is_never_retried(
    database: Database, project: ResearchProject, tmp_path: Path
) -> None:
    cfg = config()
    plan_id = await approved_plan(database, project, cfg, item("alpha"))
    job_id = await submit_item(database, plan_id, "alpha", "interrupt-0001")
    claimed = await jobs.claim(database, "worker:gone")
    assert claimed is not None and claimed.id == job_id
    async with database.transaction() as session:
        await session.execute(
            update(ExecutionJob)
            .where(ExecutionJob.id == job_id)
            .values(expires_at=func.now() - func.make_interval(0, 0, 0, 0, 0, 0, 1))
        )
    model = ScriptedModel({})
    assert await worker(database, cfg, tmp_path, model).step() is None
    assert (await job(database, job_id)).status == "interrupted"
    assert await worker(database, cfg, tmp_path, model).step() is None
    assert model.calls == []


async def test_sequence_pauses_at_its_aggregate_cap(
    database: Database, project: ResearchProject, tmp_path: Path
) -> None:
    cfg = config()
    plan_id = await approved_plan(
        database, project, cfg, item("alpha", usd="0.50"), item("beta", usd="0.50")
    )
    async with database.transaction() as session:
        seq = await jobs.submit_sequence(session, plan_id, authority(cfg, "0.75"), cfg, "seq-0001")
        await session.flush()
        seq_id = seq.id
    w = worker(database, cfg, tmp_path)
    first = await w.step()  # submits and runs alpha
    assert first is not None and first.item_key == "alpha"
    await w.step()  # beta would exceed the aggregate cap
    paused = await job(database, seq_id)
    assert paused.status == "paused"
    assert "Aggregate authority" in (paused.error or "")
    assert paused.result["committed_usd"] == "0.50"
    async with database.transaction() as session:
        children = (
            await session.scalars(select(ExecutionJob).where(ExecutionJob.sequence_id == seq_id))
        ).all()
    assert [c.item_key for c in children] == ["alpha"]

    async with database.transaction() as session:
        with pytest.raises(ConfigError, match="below"):
            await jobs.continue_sequence(session, seq_id, authority(cfg, "0.25"))
    async with database.transaction() as session:
        await jobs.continue_sequence(session, seq_id, authority(cfg, "1.00"))
    second = await w.step()
    assert second is not None and second.item_key == "beta"


async def test_sequence_pauses_when_a_prerequisite_is_unmet(
    database: Database, project: ResearchProject, tmp_path: Path
) -> None:
    cfg = config()
    plan_id = await approved_plan(
        database, project, cfg, item("alpha"), item("beta", depends_on=("alpha",))
    )
    async with database.transaction() as session:
        seq = await jobs.submit_sequence(session, plan_id, authority(cfg, "5"), cfg, "seq-dep-01")
        await session.flush()
        seq_id = seq.id
    w = worker(database, cfg, tmp_path)
    await w.step()
    await w.step()
    paused = await job(database, seq_id)
    # With offline fakes alpha does not reach sufficient coverage, so beta waits for a
    # person to accept alpha as a prerequisite.
    assert paused.status == "paused"
    assert "beta" in (paused.error or "")


async def test_plan_drafting_is_metered_and_merges_into_the_draft(
    database: Database, project: ResearchProject, tmp_path: Path
) -> None:
    cfg = config()
    await workspace(database, project)
    async with database.transaction() as session:
        plan = await plans.create_revision(session, project.id)
        await session.flush()
        plan_id = plan.id
    draft = DraftPlan(
        approach="One synthetic investigation.",
        coverage="Fixture only.",
        synthesis_scope="",
        concerns=["Synthetic concern"],
        investigations=[
            DraftInvestigation(
                key="drafted",
                title="Drafted",
                question="What does the fixture document about drafting?",
                purpose="",
                criteria=[DraftCriterion(id="c1", text="Documented drafting facts.")],
                coverage_target="",
                depends_on=[],
                expected_inputs="",
                carry_forward="",
                mode="full",
                suggested_usd=0.4,
                max_rounds=2,
                deliverable="",
                rationale="",
                assumptions=[],
                blockers=[],
                human_inquiry=[],
            )
        ],
    )
    model = ScriptedModel({"planner": lambda _request: draft})
    async with database.transaction() as session:
        queued = await jobs.submit_plan_draft(
            session,
            plan_id,
            authority(cfg, "0.50"),
            cfg,
            "draft-0001",
            selected=[],
            instructions="",
            profile=None,
        )
        await session.flush()
        job_id = queued.id
    await worker(database, cfg, tmp_path, model).step()
    done = await job(database, job_id)
    assert done.status == "completed", done.error
    assert model.count("planner") == 1
    async with database.transaction() as session:
        plan = await session.get(ResearchPlan, plan_id)
        assert plan is not None and plan.status == "draft"
        keys = [i["key"] for i in plan.content["investigations"]]
        assert keys == ["drafted"]
        assert plan.content["investigations"][0]["status"] == "proposed"
        assert Decimal(plan.content["investigations"][0]["limits"]["max_usd"]) <= Decimal("5")
        assert plan.provenance["drafts"][0]["concerns"] == ["Synthetic concern"]
        planning = (
            await session.scalars(
                select(ResearchRun).where(
                    ResearchRun.project_id == project.id, ResearchRun.mode == "planning"
                )
            )
        ).one()
        assert planning.owner is None
    with pytest.raises(ConfigError, match="5"):
        async with database.transaction() as session:
            await jobs.submit_plan_draft(
                session,
                plan_id,
                authority(cfg, "6"),
                cfg,
                "draft-0002",
                selected=[],
                instructions="",
                profile=None,
            )


async def test_cancelling_a_running_job_stops_its_run(
    database: Database, project: ResearchProject, tmp_path: Path
) -> None:
    import asyncio

    from pipeline_harness import handlers

    cfg = config()
    plan_id = await approved_plan(database, project, cfg, item("alpha"))
    job_id = await submit_item(database, plan_id, "alpha", "cancel-running1")
    started = asyncio.Event()
    scripted = ScriptedModel(handlers())

    class SlowModel:
        """The first model call blocks until the person's cancellation has landed."""

        async def complete(self, role, request, schema, *, instructions=""):  # type: ignore[no-untyped-def]
            started.set()
            await asyncio.sleep(1.0)
            return await scripted.complete(role, request, schema, instructions=instructions)

    w = worker(database, cfg, tmp_path, SlowModel())  # type: ignore[arg-type]
    running = asyncio.create_task(w.step())
    await asyncio.wait_for(started.wait(), 10)
    async with database.transaction() as session:
        await jobs.cancel(session, job_id)
    await asyncio.wait_for(running, 30)
    done = await job(database, job_id)
    assert done.status == "cancelled", (done.status, done.error)
    async with database.transaction() as session:
        run = await session.get(ResearchRun, done.run_id)
        assert run is not None and run.status == "cancelled"
        assert run.owner is None


async def test_a_crashed_run_is_resumed_as_the_same_run(
    database: Database, project: ResearchProject, tmp_path: Path
) -> None:
    from pipeline_fakes import SimulatedCrash
    from pipeline_harness import handlers

    cfg = config()
    plan_id = await approved_plan(database, project, cfg, item("alpha"))
    job_id = await submit_item(database, plan_id, "alpha", "crash-resume-01")
    crashing = ScriptedModel(handlers(), crash_on=("planner", 1))
    with pytest.raises(SimulatedCrash):
        await worker(database, cfg, tmp_path, crashing).step()
    async with database.transaction() as session:
        await session.execute(
            update(ExecutionJob)
            .where(ExecutionJob.id == job_id)
            .values(expires_at=func.now() - func.make_interval(0, 0, 0, 0, 0, 0, 1))
        )
    await jobs.mark_interrupted(database)
    crashed = await job(database, job_id)
    assert crashed.status == "interrupted"
    assert crashed.run_id is not None
    async with database.transaction() as session:
        resume = await jobs.submit_resume(
            session, crashed.run_id, authority(cfg), cfg, ANCHOR, "resume-0000001"
        )
        await session.flush()
        resume_id = resume.id
    healthy = ScriptedModel(handlers())
    await worker(database, cfg, tmp_path, healthy).step()
    resumed = await job(database, resume_id)
    assert resumed.status == "completed", resumed.error
    assert resumed.run_id == crashed.run_id
    async with database.transaction() as session:
        runs = (
            await session.scalars(select(ResearchRun).where(ResearchRun.project_id == project.id))
        ).all()
    assert [r.id for r in runs] == [crashed.run_id]
