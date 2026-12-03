"""Prepare evidence-backed reconciliation proposals without applying them."""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy import select

from research_engine.config import Configuration
from research_engine.db.models import AgentExecution, ResearchBudget, ResearchRun, UsageRecord
from research_engine.db.session import Database
from research_engine.services.accounting import (
    combine,
    components_from_usage,
    effective_components,
    financial_summary,
    reservation_estimate,
    scoped_configuration,
    search_components,
)
from research_engine.services.reconciliation import AdjustmentProposal


async def prepare_finances(
    database: Database, project_id: uuid.UUID, run_id: uuid.UUID, config: Configuration
) -> dict[str, Any]:
    async with database.transaction() as session:
        run = await session.get(ResearchRun, run_id)
        if run is None or run.project_id != project_id:
            raise ValueError("Run is not in this project")
        config = scoped_configuration(config, run.provenance.get("project_config", {}))
        before = await financial_summary(session, project_id)
        entries = list(
            await session.scalars(
                select(UsageRecord).where(
                    UsageRecord.run_id == run_id, UsageRecord.task_id.is_not(None)
                )
            )
        )
        proposals = []
        delta = Decimal(0)
        for entry in entries:
            if not entry.details.get("conservative_allocation_charge") or not entry.details.get(
                "worker_usage", {}
            ).get("usage_complete"):
                continue
            worker = entry.details["worker_usage"]
            operations = list(
                await session.scalars(
                    select(AgentExecution).where(
                        AgentExecution.run_id == run_id, AgentExecution.task_id == entry.task_id
                    )
                )
            )
            agents = [e for e in operations if e.agent != "researcher"]
            if not agents or any(
                e.status != "completed" or not e.provenance.get("usage_complete") for e in agents
            ):
                continue
            measured = combine(
                [
                    components_from_usage(worker, provider=entry.provider, agent="researcher"),
                    *[
                        components_from_usage(
                            e.provenance, provider=e.provider or "unknown", agent=e.agent
                        )
                        for e in agents
                    ],
                ]
            )
            components = combine(
                [measured, search_components(worker, config, missing_history=True)]
            )
            current, revision = await effective_components(session, entry)
            if revision:
                continue
            proposal = AdjustmentProposal(
                usage_id=entry.id,
                expected_revision=revision,
                evidence_key="human:completed-receipts:" + str(entry.id),
                reason="Persisted completed model receipts replace the full allocation; retain standard-rate search estimate and explicit contingency. No unreceipted failed-operation exposure is released. Dashboard aggregates are not task receipts.",
                components=components,
            )
            proposals.append(proposal.model_dump(mode="json"))
            delta += components.exposure - current.exposure
        amount = await reservation_estimate(
            session, project_id, config, Decimal(str(config.limits.task_cost))
        )
        # Do not infer which business tasks to retry: the separately validated plan
        # supplies the two investigation identities. This forecasts their reservations.
        reservations = 2 * amount
        project_available = Decimal(before["available_scheduling_budget"]) - delta
        run_budget = await session.scalar(
            select(ResearchBudget).where(
                ResearchBudget.project_id == project_id,
                ResearchBudget.scope == "run",
                ResearchBudget.scope_id == run_id,
            )
        )
        run_available = (
            run_budget.limit - run_budget.spent - run_budget.reserved - delta
            if run_budget
            else Decimal(0)
        )
        planning = Decimal(
            str(
                min(
                    run.provenance.get("project_config", {})
                    .get("planning", {})
                    .get("operation_budget", 2),
                    config.limits.task_cost,
                )
            )
        )
        return {
            "before": before,
            "adjustment_proposals": proposals,
            "after_preview": {
                "project_exposure": str(Decimal(before["total_exposure"]) + delta),
                "available_project_scheduling_budget": str(project_available),
                "available_run_scheduling_budget": str(run_available),
                "per_retry_reservation": str(amount),
                "two_retry_reservations": str(reservations),
                "following_director_reservation": str(planning),
                "sufficient_existing_budget": min(project_available, run_available)
                >= reservations + planning,
                "remaining_after_retry_and_planning_reservations": str(
                    min(project_available, run_available) - reservations - planning
                ),
            },
            "profile": config.execution_profile,
            "ledger_modified": False,
            "paid_calls_executed": False,
            "warning": "After values are conditional on explicit reconciliation approval; current ledger and scheduling availability are unchanged",
        }
