"""Synthetic linked attempts keep cumulative limits without settling old work twice."""

from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from sqlalchemy import select

from research_engine.acquisition_resources_config import ResearchStagePolicy
from research_engine.db.models import AgentExecution, AuditEvent, ResearchRun, UsageRecord
from research_engine.services.accounting import (
    cumulative_model_dispatches,
    dispatched_provider_calls,
    investigation_active_seconds,
    research_task_ids,
    unsettled_executions,
)
from research_engine.services.acquisition_resources import ResearchStageBudget
from research_engine.services.tasks import TaskRepository


@pytest.fixture
async def linked(database, project):
    async with database.transaction() as session:
        run = ResearchRun(
            project_id=project.id,
            config_hash="synthetic-continuation",
            settings={},
            provenance={"execution_protocol": "canonical-v1"},
        )
        session.add(run)
        await session.flush()
        tasks = TaskRepository(session, project.id)
        old, _ = await tasks.add("Synthetic retained knowledge investigation")
        old.status = "blocked"
        old.provenance = {"run_id": str(run.id)}
        new = await tasks.retry(old.id, "Reviewed retained-only continuation", Decimal(".70"))
        new.provenance = {
            **new.provenance,
            "run_id": str(run.id),
            "research_continuation": {
                "source_run_id": str(run.id),
                "source_task_ids": [str(old.id)],
                "retained_only": True,
            },
        }
        await session.flush()
    return project.id, run.id, old.id, new.id


async def test_cumulative_counters_include_linked_attempts_but_settlement_does_not(
    database, linked
):
    project_id, run_id, old_id, new_id = linked
    policy = ResearchStagePolicy(enabled=True)
    old_keys = []
    async with database.transaction() as session:
        # Same scale and stages as the persisted M2 attempt: 24 models, six searches.
        stages = ["extraction"] * 8 + ["verification"] * 6 + ["coverage"] * 10
        for index, stage in enumerate([*stages, *(["acquisition"] * 6), "extraction"]):
            current = index == 30
            task_id = new_id if current else old_id
            kind = "search" if stage == "acquisition" else "model"
            dispatch = f"synthetic-dispatch-{index}"
            operation = AgentExecution(
                project_id=project_id,
                run_id=run_id,
                task_id=task_id,
                agent="acquisition_search" if kind == "search" else "acquisition_extractor",
                operation_key=f"synthetic-operation-{index}",
                status="completed",
                duration_seconds=5 if current else 10,
                provenance={},
            )
            session.add(operation)
            await session.flush()
            if current:
                new_operation_id = operation.id
            else:
                old_keys.append(f"{operation.id}:retry:0")
            receipt = (
                {
                    "provider": "openai",
                    "request_id": dispatch,
                    "usage_available": True,
                    "estimated_cost": ".001",
                }
                if kind == "model"
                else {"provider": "tavily", "credits": 2, "usd_per_credit": ".008"}
            )
            details = {
                "dispatch_id": dispatch,
                "execution_id": str(operation.id),
                "kind": kind,
                "research_resources": {
                    "baseline_id": policy.baseline_id,
                    "stage": stage,
                    "cost_ceiling": ".016" if kind == "search" else ".002",
                },
            }
            session.add_all(
                [
                    AuditEvent(
                        project_id=project_id,
                        run_id=run_id,
                        task_id=task_id,
                        actor="engine",
                        event="provider_dispatch_started",
                        details=details,
                    ),
                    AuditEvent(
                        project_id=project_id,
                        run_id=run_id,
                        task_id=task_id,
                        actor="engine",
                        event="provider_usage_received",
                        details={"dispatch_id": dispatch, "receipt": receipt},
                    ),
                ]
            )
            # A durable mirror of a start must never consume another physical call.
            if current:
                session.add(
                    AuditEvent(
                        project_id=project_id,
                        run_id=run_id,
                        task_id=task_id,
                        actor="engine",
                        event="provider_dispatch_started",
                        details=details,
                    )
                )
        session.add_all(
            [
                AuditEvent(
                    project_id=project_id,
                    run_id=run_id,
                    task_id=old_id,
                    actor="engine",
                    event="agent_operation_failed",
                    details={"duration_seconds": 2},
                ),
                UsageRecord(
                    project_id=project_id,
                    run_id=run_id,
                    task_id=old_id,
                    operation_key="synthetic-original-settlement",
                    provider="aggregate",
                    cost=Decimal(".236896"),
                    details={"charged_operation_keys": old_keys},
                ),
            ]
        )
    async with database.transaction() as session:
        assert await research_task_ids(session, run_id, new_id) == {old_id, new_id}
        assert await cumulative_model_dispatches(session, run_id, new_id) == 25
        assert await dispatched_provider_calls(session, run_id, new_id) == 31
        assert await investigation_active_seconds(session, run_id, new_id) == 307
        snapshot = await ResearchStageBudget(policy).snapshot(
            session, project_id=project_id, run_id=run_id, task_id=new_id
        )
        assert snapshot["stages"]["extraction"]["model_calls"] == 9
        assert snapshot["stages"]["verification"]["model_calls"] == 6
        assert snapshot["stages"]["coverage"]["model_calls"] == 10
        assert snapshot["stages"]["acquisition"]["search_calls"] == 6
        assert snapshot["total_cost"] == Decimal(".121")
        assert [row.id for row in await unsettled_executions(session, run_id, new_id)] == [
            new_operation_id
        ]
        assert await unsettled_executions(session, run_id, old_id) == []
        original = await session.scalar(select(UsageRecord).where(UsageRecord.task_id == old_id))
        assert original.cost == Decimal(".236896")
        assert original.details["charged_operation_keys"] == old_keys


@pytest.mark.parametrize("defect", ["run", "missing", "unrelated", "duplicate", "cycle"])
async def test_continuation_scope_rejects_invalid_lineage(database, linked, defect):
    _, run_id, old_id, new_id = linked
    async with database.transaction() as session:
        tasks = TaskRepository(session, linked[0])
        new = await tasks.get(new_id)
        continuation = dict(new.provenance["research_continuation"])
        if defect == "run":
            continuation["source_run_id"] = str(uuid.uuid4())
        elif defect == "missing":
            continuation["source_task_ids"] = []
        elif defect == "unrelated":
            continuation["source_task_ids"] = [str(uuid.uuid4())]
        elif defect == "duplicate":
            continuation["source_task_ids"] = [str(old_id), str(old_id)]
        else:
            old = await tasks.get(old_id)
            old.provenance = {**old.provenance, "retry_of": str(new_id)}
        new.provenance = {**new.provenance, "research_continuation": continuation}
    async with database.transaction() as session:
        with pytest.raises(ValueError, match="continuation"):
            await research_task_ids(session, run_id, new_id)


async def test_ordinary_retry_does_not_implicitly_inherit_knowledge_or_resources(database, linked):
    _, run_id, _, new_id = linked
    async with database.transaction() as session:
        new = await TaskRepository(session, linked[0]).get(new_id)
        new.provenance = {
            key: value for key, value in new.provenance.items() if key != "research_continuation"
        }
    async with database.transaction() as session:
        assert await research_task_ids(session, run_id, new_id) == {new_id}
        assert await research_task_ids(session, run_id, None) == set()
