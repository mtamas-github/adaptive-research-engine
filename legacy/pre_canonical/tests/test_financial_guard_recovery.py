"""Exercise the real operation/preflight/receipt path with recorded HTTP only."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from sqlalchemy import select
from test_acquisition import seed_native

from research_engine.agents.acquisition import SearchPlan
from research_engine.db.models import AgentExecution, AuditEvent, ResearchTask
from research_engine.providers.diagnostics import SemanticValidationError
from research_engine.services.acquisition_v2 import EvidenceAcquisitionV2
from research_engine.services.budgets import BudgetExhausted


async def controller_fixture(database, project, settings, *, epoch=None):
    engine, recording, run, task = await seed_native(database, project, settings)
    engine.config.acquisition.processing_version = 2
    async with database.transaction() as session:
        current = await session.get(ResearchTask, task.id)
        current.provenance = {
            **current.provenance,
            "reservation": "0",
            **({"investigation_epoch": epoch} if epoch else {}),
        }
    controller = EvidenceAcquisitionV2(engine, project.id, run.id, task.id)
    controller.epoch = epoch
    return controller, recording


async def operations(controller):
    async with controller.engine.db.transaction() as session:
        rows = list(
            await session.scalars(
                select(AgentExecution)
                .where(AgentExecution.run_id == controller.run_id)
                .order_by(AgentExecution.created_at, AgentExecution.id)
            )
        )
    return rows


def preserved(row):
    return {
        "id": row.id,
        "status": row.status,
        "error": row.error,
        "retry_count": row.retry_count,
        "output": row.output,
        "provenance": row.provenance,
        "duration_seconds": row.duration_seconds,
    }


async def unblock(controller):
    async with controller.engine.db.transaction() as session:
        task = await session.get(ResearchTask, controller.task_id)
        task.provenance = {**task.provenance, "reservation": "4"}


@pytest.mark.parametrize("epoch", [None, "guard-recovery-fixture"])
async def test_guard_recovery_preserves_failures_rechecks_preflight_and_replays_cache(
    database, project, settings, epoch
):
    with patch.dict("os.environ", {"ARE_OFFLINE_MODEL_KEY": "offline"}):
        controller, recording = await controller_fixture(database, project, settings, epoch=epoch)
        for _ in range(2):
            with pytest.raises(BudgetExhausted, match="allocation"):
                await controller.model("verify:batch", "verifier", SearchPlan, {})
        failed = await operations(controller)
        assert len(failed) == 2 and not recording.model_calls
        original = [preserved(row) for row in failed]
        assert all(row.provenance["failure"]["dispatched"] is False for row in failed)
        assert failed[1].operation_key.endswith("verify:batch:guard-recovery:1")

        await unblock(controller)
        result = await controller.model("verify:batch", "verifier", SearchPlan, {})
        assert isinstance(result, SearchPlan) and len(recording.model_calls) == 1
        again = await controller.model("verify:batch", "verifier", SearchPlan, {})
        assert again == result and len(recording.model_calls) == 1
        final = await operations(controller)
        assert len(final) == 3
        assert [preserved(row) for row in final[:2]] == original
        assert final[-1].operation_key.endswith("verify:batch:guard-recovery:2")
        assert final[-1].status == "completed"
        async with database.transaction() as session:
            events = list(
                await session.scalars(
                    select(AuditEvent).where(
                        AuditEvent.run_id == controller.run_id,
                        AuditEvent.event == "provider_dispatch_started",
                    )
                )
            )
        assert [event.details["execution_id"] for event in events] == [str(final[-1].id)]


@pytest.mark.parametrize("inconsistent", ["dispatched", "durable_dispatch", "unknown_dispatch"])
async def test_guard_recovery_fails_closed_without_proof_of_no_dispatch(
    database, project, settings, inconsistent
):
    with patch.dict("os.environ", {"ARE_OFFLINE_MODEL_KEY": "offline"}):
        controller, recording = await controller_fixture(database, project, settings)
        with pytest.raises(BudgetExhausted):
            await controller.model("verify:batch", "verifier", SearchPlan, {})
        old = (await operations(controller))[0]
        async with database.transaction() as session:
            row = await session.get(AgentExecution, old.id)
            if inconsistent == "durable_dispatch":
                session.add(
                    AuditEvent(
                        project_id=controller.project_id,
                        run_id=controller.run_id,
                        task_id=controller.task_id,
                        actor="verifier",
                        event="provider_dispatch_started",
                        details={"execution_id": str(row.id), "dispatch_id": "fixture-only"},
                    )
                )
            else:
                row.provenance = {
                    **row.provenance,
                    "failure": {
                        **row.provenance["failure"],
                        "dispatched": True if inconsistent == "dispatched" else None,
                    },
                }
        await unblock(controller)
        before = preserved((await operations(controller))[0])
        with pytest.raises(ValueError, match="technical review required"):
            await controller.model("verify:batch", "verifier", SearchPlan, {})
        assert not recording.model_calls
        after = await operations(controller)
        assert len(after) == 1 and preserved(after[0]) == before


async def test_guard_recovery_does_not_bypass_cumulative_model_call_ceiling(
    database, project, settings
):
    with patch.dict("os.environ", {"ARE_OFFLINE_MODEL_KEY": "offline"}):
        controller, recording = await controller_fixture(database, project, settings)
        with pytest.raises(BudgetExhausted):
            await controller.model("verify:batch", "verifier", SearchPlan, {})
        await unblock(controller)
        await controller.model("already-dispatched", "verifier", SearchPlan, {})
        assert len(recording.model_calls) == 1
        controller.config.max_model_calls = 1
        with pytest.raises(BudgetExhausted, match="model-call ceiling"):
            await controller.model("verify:batch", "verifier", SearchPlan, {})
        assert len(await operations(controller)) == 2 and len(recording.model_calls) == 1


async def test_guard_recovery_preserves_bounded_semantic_repair_and_successful_replay(
    database, project, settings
):
    with patch.dict("os.environ", {"ARE_OFFLINE_MODEL_KEY": "offline"}):
        controller, recording = await controller_fixture(database, project, settings)
        with pytest.raises(BudgetExhausted):
            await controller.model("verify:batch", "verifier", SearchPlan, {})
        await unblock(controller)
        validations = 0

        def validate(value):
            nonlocal validations
            validations += 1
            if validations == 1:
                raise SemanticValidationError("Recorded invalid field", "rationale", "bad", "good")

        await controller.model("verify:batch", "verifier", SearchPlan, {}, validate=validate)
        assert len(recording.model_calls) == 2
        await controller.model("verify:batch", "verifier", SearchPlan, {}, validate=validate)
        assert len(recording.model_calls) == 2
        rows = await operations(controller)
        assert len(rows) == 3
        assert rows[0].error == "BudgetExhausted"
        assert rows[1].output["rejected"]
        assert rows[1].operation_key.endswith("verify:batch:guard-recovery:1")
        assert rows[2].operation_key.endswith("verify:batch:repair:1")
