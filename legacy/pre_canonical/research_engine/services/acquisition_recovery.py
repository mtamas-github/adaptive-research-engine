"""Explicit stage recovery. No graph rewind, new research wave or automatic spending."""

from __future__ import annotations

import hashlib
import uuid
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import select, text

from research_engine.db.models import AgentExecution, AuditEvent, ResearchBudget, ResearchRun
from research_engine.services.accounting import dispatched_provider_calls
from research_engine.services.budgets import BudgetManager
from research_engine.services.runtime import ActiveRunClock
from research_engine.services.tasks import TaskRepository, transition

if TYPE_CHECKING:
    from research_engine.workflow.engine import Engine


async def recover_acquisition(
    engine: Engine,
    run_id: uuid.UUID,
    task_id: uuid.UUID,
    *,
    apply: bool = False,
    allow_paid: bool = False,
) -> dict[str, Any]:
    if apply and not allow_paid:
        raise ValueError(
            "Acquisition continuation requires explicit --allow-paid; preview is unpaid"
        )
    key = int.from_bytes(hashlib.sha256(run_id.bytes).digest()[:8], "big", signed=True)
    async with engine.db.engine.connect() as connection:
        if not await connection.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": key}):
            raise ValueError("Run is already being driven")
        await connection.commit()
        try:
            async with engine.db.transaction() as session:
                run = await session.get(ResearchRun, run_id)
                if (
                    not run
                    or run.status not in {"completed", "paused", "review"}
                    or run.active_started_at
                ):
                    raise ValueError("Stage recovery requires an idle completed/paused/review run")
                if not engine.config.acquisition.enabled:
                    raise ValueError(
                        "Historical legacy runs cannot silently switch acquisition architecture; use an explicitly approved continuation"
                    )
                repo = TaskRepository(session, run.project_id)
                await repo.project_lock()
                task = await repo.get(task_id)
                if task.provenance.get("run_id") != str(run_id) or task.status not in {
                    "blocked",
                    "failed",
                }:
                    raise ValueError("Only this run's unresolved acquisition task can be recovered")
                if task.provenance.get("superseded_by"):
                    raise ValueError("Task has been superseded; inspect the current retry")
                operations = list(
                    await session.scalars(
                        select(AgentExecution).where(
                            AgentExecution.run_id == run_id, AgentExecution.task_id == task_id
                        )
                    )
                )
                if any(e.status == "started" for e in operations):
                    raise ValueError(
                        "An operation has an uncertain outcome; reconcile its receipt before another dispatch"
                    )
                allocation = Decimal(str(engine.config.accounting.minimum_task_reservation))
                if approved := task.provenance.get("approved_allocation"):
                    budget = await session.scalar(
                        select(ResearchBudget).where(
                            ResearchBudget.project_id == run.project_id,
                            ResearchBudget.scope == "task",
                            ResearchBudget.scope_id == task_id,
                        )
                    )
                    if not budget:
                        raise ValueError("The approved investigation task budget is missing")
                    # Continue within the original authorization, without replacing
                    # a genuine investigation with the generic minimum allocation.
                    allocation = (
                        min(Decimal(str(approved)), budget.limit) - budget.spent - budget.reserved
                    )
                result = {
                    "run_id": str(run_id),
                    "task_id": str(task_id),
                    "wave_preserved": run.wave,
                    "attempt_count_preserved": task.attempt_count,
                    "completed_operations": [
                        e.operation_key for e in operations if e.status == "completed"
                    ],
                    "failed_operations": [
                        e.operation_key for e in operations if e.status == "failed"
                    ],
                    "applied": False,
                    "paid_calls": 0,
                    "recovery_allocation_usd": str(allocation),
                }
                if not apply:
                    return result
                calls_before = await dispatched_provider_calls(session, run_id, task_id)
                token = str(uuid.uuid4())
                await BudgetManager(session, run.project_id).reserve(run_id, task_id, allocation)
                previous = {
                    "status": task.status,
                    "error": task.error,
                    "failure": task.provenance.get("failure"),
                    "wave": run.wave,
                    "active_seconds": run.active_seconds,
                }
                original_status, original_stop = run.status, run.stop_reason
                run.status, run.stop_reason = "paused", "acquisition_stage_recovery"
                if task.status == "blocked":
                    transition(task, "pending")
                transition(task, "running")
                task.provenance = {
                    **task.provenance,
                    "reservation": str(allocation),
                    "processing_settlement_key": f"{task_id}:acquisition-recovery:{token}",
                }
                session.add(
                    AuditEvent(
                        project_id=run.project_id,
                        run_id=run_id,
                        task_id=task_id,
                        actor="human",
                        event="acquisition_recovery_authorized",
                        details=previous,
                    )
                )
                project_id = run.project_id
            clock = ActiveRunClock(engine.db, run_id)
            engine.clocks[run_id] = clock
            try:
                await clock.start()
                await engine._task(project_id, run_id, task_id)
                await engine.reports.process_pending(project_id, task_id=task_id)
            finally:
                try:
                    await clock.pause()
                finally:
                    engine.clocks.pop(run_id, None)
                    async with engine.db.transaction() as session:
                        current = await session.get(ResearchRun, run_id)
                        assert current
                        if current.status == "paused":
                            current.status, current.stop_reason = original_status, original_stop
            async with engine.db.transaction() as session:
                task = await TaskRepository(session, project_id).get(task_id)
                return {
                    **result,
                    "applied": True,
                    "status": task.status,
                    "paid_calls": await dispatched_provider_calls(session, run_id, task_id)
                    - calls_before,
                    "paid_operations_allowed": True,
                    "research_wave_added": False,
                }
        finally:
            await connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": key})
            await connection.commit()
