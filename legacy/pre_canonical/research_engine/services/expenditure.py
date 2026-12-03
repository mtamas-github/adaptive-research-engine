"""Read-only reconciliation. Ledger allocations are never mistaken for invoices."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select

from research_engine.db.models import (
    AgentExecution,
    ResearchBudget,
    ResearchRun,
    ResearchTask,
    UsageRecord,
)
from research_engine.db.session import Database
from research_engine.services.accounting import execution_components


def receipt_components(metadata: dict[str, Any]) -> tuple[float, float]:
    receipts = metadata.get("usage_receipts")
    if receipts:
        return (
            sum(float(r["actual_cost"]) for r in receipts if r.get("actual_cost") is not None),
            sum(
                float(r.get("estimated_cost") or 0)
                for r in receipts
                if r.get("actual_cost") is None
            ),
        )
    if metadata.get("actual_cost") is not None:
        return float(metadata["actual_cost"]), 0
    known = float(metadata.get("actual_known_cost") or 0)
    accounted = metadata.get("accounted_cost")
    estimated = metadata.get("estimated_cost")
    return known, max(0, float(accounted if accounted is not None else estimated or 0) - known)


async def reconcile(database: Database, run_id: uuid.UUID) -> dict[str, Any]:
    async with database.transaction() as session:
        run = await session.get(ResearchRun, run_id)
        if run is None:
            raise ValueError("Unknown run")
        usage = list(await session.scalars(select(UsageRecord).where(UsageRecord.run_id == run.id)))
        executions = list(
            await session.scalars(select(AgentExecution).where(AgentExecution.run_id == run.id))
        )
        task_ids = {e.task_id for e in executions if e.task_id} | {
            u.task_id for u in usage if u.task_id
        }
        tasks = []
        for task_id in sorted(task_ids, key=str):
            task = await session.get(ResearchTask, task_id)
            operations = [e for e in executions if e.task_id == task_id]
            actual_known = estimated_only = 0.0
            unknown_operations = []
            for operation in operations:
                components, unknown = await execution_components(session, operation)
                actual_known += float(components.confirmed)
                estimated_only += float(components.token_estimated + components.search_estimated)
                if unknown:
                    unknown_operations.append(
                        {
                            "execution_id": str(operation.id),
                            "operation_key": operation.operation_key,
                            "status": operation.status,
                            "failure": operation.provenance.get("failure"),
                            "missing_expenditure_is_not_zero": True,
                        }
                    )
            entries = [u for u in usage if u.task_id == task_id]
            task_budget = await session.scalar(
                select(ResearchBudget).where(
                    ResearchBudget.project_id == run.project_id,
                    ResearchBudget.scope == "task",
                    ResearchBudget.scope_id == task_id,
                )
            )
            tasks.append(
                {
                    "task_id": str(task_id),
                    "status": task.status if task else None,
                    "booked_allocation_usd": sum(float(u.cost) for u in entries),
                    "provider_reported_known_usd": actual_known,
                    "estimated_only_components_usd": estimated_only,
                    "known_components_usd": actual_known + estimated_only,
                    "actual_total_usd": None
                    if unknown_operations or estimated_only
                    else actual_known,
                    "unknown_expenditure": bool(unknown_operations),
                    "unknown_operations": unknown_operations,
                    "reserved_usd": float(task_budget.reserved) if task_budget else None,
                }
            )
        budgets = list(
            await session.scalars(
                select(ResearchBudget).where(ResearchBudget.project_id == run.project_id)
            )
        )
        from research_engine.services.accounting import financial_summary

        return {
            "financial_summary": await financial_summary(session, run.project_id, run_id),
            "project_financial_summary": await financial_summary(session, run.project_id),
            "run_id": str(run_id),
            "tasks": tasks,
            "planning": [
                {
                    "operation_key": u.operation_key,
                    "booked_usd": float(u.cost),
                    "cost_kind": u.cost_kind,
                    "receipt_components": dict(
                        zip(
                            ("provider_reported_known_usd", "estimated_only_components_usd"),
                            receipt_components(u.details),
                            strict=True,
                        )
                    ),
                    "unknown_expenditure": not u.details.get("usage_complete", False),
                }
                for u in usage
                if u.task_id is None
            ],
            "budgets": [
                {
                    "scope": b.scope,
                    "scope_id": str(b.scope_id),
                    "limit_usd": float(b.limit),
                    "spent_usd": float(b.spent),
                    "reserved_usd": float(b.reserved),
                    "remaining_usd": float(b.limit - b.spent - b.reserved),
                }
                for b in budgets
            ],
            "ledger_modified": False,
            "paid_calls_executed": False,
            "notes": [
                "Provider-reported known cost is a subtotal, not proof of the total bill",
                "Estimated-only amounts exclude components with actual provider cost",
                "Conservative allocation charges retain unmeasured expenditure; no automatic refunds",
            ],
        }
