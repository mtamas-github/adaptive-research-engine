"""Native failed-export checkpoint recovery never bypasses factual approval."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace as N

import pytest
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from sqlalchemy import func, select

from research_engine.db.models import (
    AgentExecution,
    HumanReview,
    ResearchBudget,
    ResearchRun,
    ResearchTask,
    UsageRecord,
)
from research_engine.services import research_exports
from research_engine.services.tasks import TaskRepository
from research_engine.workflow.engine import Engine


@pytest.fixture
async def failed_export(database, project, settings, config, monkeypatch):
    config.workflow.research_only = True
    engine = Engine(database, settings, config, N())
    run = await engine.create_run(project.id)
    async with database.transaction() as session:
        task, _ = await TaskRepository(session, project.id).add("OFFLINE factual fixture")
        task.status, task.attempt_count = "blocked", 1
        task.provenance = {"run_id": str(run.id), "knowledge_committed": True}
        review = HumanReview(
            project_id=project.id,
            run_id=run.id,
            review_key=f"research-only:{task.id}",
            reason="OFFLINE partial research requires factual review",
            status="pending",
            context={"task_id": str(task.id), "research_only": True},
        )
        session.add(review)
        usage = UsageRecord(
            project_id=project.id,
            run_id=run.id,
            task_id=task.id,
            operation_key=f"{task.id}:attempt:1",
            provider="offline",
            cost=0,
            details={"usage_complete": True, "unknown_cost": False},
        )
        session.add(usage)
        current = await session.get(ResearchRun, run.id)
        current.status, current.wave = "running", 1
        await session.flush()
        task_id, review_id, usage_id = task.id, review.id, usage.id

    async def failure(*args, **kwargs):
        raise ValueError("OFFLINE simulated export validation failure")

    monkeypatch.setattr(research_exports, "export_research_run", failure)
    async with AsyncPostgresSaver.from_conn_string(settings.checkpoint_url) as saver:
        saver.serde = JsonPlusSerializer(allowed_msgpack_modules=[])
        graph = engine.graph(saver)
        cfg = {"configurable": {"thread_id": str(run.id)}}
        await graph.aupdate_state(
            cfg,
            {
                "project_id": str(project.id),
                "run_id": str(run.id),
                "selected": [str(task_id)],
                "route": "execute",
            },
            as_node="schedule",
        )
        with pytest.raises(ValueError, match="simulated export"):
            await graph.ainvoke(None, cfg, durability="sync")
        snapshot = await graph.aget_state(cfg)
        assert snapshot.next == ("execute",) and snapshot.tasks[0].error
    exports = []

    async def export(*args, **kwargs):
        exports.append(True)
        return "OFFLINE export complete"

    monkeypatch.setattr(research_exports, "export_research_run", export)
    return N(
        engine=engine,
        run_id=run.id,
        task_id=task_id,
        review_id=review_id,
        usage_id=usage_id,
        exports=exports,
    )


async def test_native_resume_finishes_settled_export_then_stops_at_pending_review(
    database, failed_export
):
    f = failed_export
    result = await f.engine.invoke(f.run_id, resume=True)
    assert result.get("__interrupt__") and f.exports == [True]
    async with database.transaction() as session:
        task = await session.get(ResearchTask, f.task_id)
        run = await session.get(ResearchRun, f.run_id)
        review = await session.get(HumanReview, f.review_id)
        assert task.status == "blocked" and task.attempt_count == 1
        assert run.status == "review" and run.wave == 1
        assert review.status == "pending" and not review.resolution
        assert (
            await session.scalar(
                select(func.count()).select_from(UsageRecord).where(UsageRecord.run_id == f.run_id)
            )
            == 1
        )
        assert (
            await session.scalar(
                select(func.count())
                .select_from(AgentExecution)
                .where(AgentExecution.run_id == f.run_id)
            )
            == 0
        )
    # An ordinary review interrupt still requires human resolution.
    with pytest.raises(ValueError, match="Resolve pending reviews"):
        await f.engine.invoke(f.run_id, resume=True)
    assert f.exports == [True]


@pytest.mark.parametrize("unsafe", ["running", "unsettled", "unknown", "reserved", "strategic"])
async def test_pending_review_does_not_allow_paid_or_unsettled_research_resume(
    database, failed_export, unsafe
):
    f = failed_export
    async with database.transaction() as session:
        if unsafe == "running":
            task = await session.get(ResearchTask, f.task_id)
            task.status = "running"
        elif unsafe == "unsettled":
            session.add(
                AgentExecution(
                    project_id=(await session.get(ResearchRun, f.run_id)).project_id,
                    run_id=f.run_id,
                    task_id=f.task_id,
                    agent="verifier",
                    operation_key="OFFLINE unsettled attempt",
                    status="started",
                )
            )
        elif unsafe == "unknown":
            usage = await session.get(UsageRecord, f.usage_id)
            usage.details = {"usage_complete": False, "unknown_cost": True}
        elif unsafe == "reserved":
            budget = await session.scalar(
                select(ResearchBudget).where(
                    ResearchBudget.scope == "run", ResearchBudget.scope_id == f.run_id
                )
            )
            budget.reserved = Decimal(".01")
        else:
            f.engine.config.workflow.research_only = False
            run = await session.get(ResearchRun, f.run_id)
            run.settings = f.engine.config.model_dump(mode="json")
            run.config_hash = f.engine.config.fingerprint()
    with pytest.raises(ValueError, match="Resolve pending reviews"):
        await f.engine.invoke(f.run_id, resume=True)
    assert not f.exports
