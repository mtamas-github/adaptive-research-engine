"""Human initiated, unpaid recovery. No inference, approvals or ledger rewrites."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select

from research_engine.agents.schemas import StrategicPlan
from research_engine.config import Configuration
from research_engine.db.models import (
    AuditEvent,
    HumanReview,
    InvestigationPlan,
    ResearchBudget,
    ResearchRun,
)
from research_engine.db.session import Database
from research_engine.project_config import ProjectResearchConfig
from research_engine.services.strategy import apply_plan
from research_engine.services.tasks import TaskRepository


async def submit_repair(
    database: Database,
    plan_id: uuid.UUID,
    payload: dict[str, Any],
    note: str,
    *,
    validate_only: bool = False,
) -> dict[str, Any]:
    if not note.strip():
        raise ValueError("A repair explanation is required")
    validated = StrategicPlan.model_validate(payload)
    async with database.transaction() as session:
        original = await session.get(InvestigationPlan, plan_id)
        if original is None or original.status != "rejected":
            raise ValueError("Repair requires a rejected investigation plan")
        await TaskRepository(session, original.project_id).project_lock()
        run = await session.get(ResearchRun, original.run_id)
        assert run
        if run.status not in {"review", "paused"} or run.active_started_at is not None:
            raise ValueError("Repair requires an idle run awaiting review or paused")
        attempts = (
            await session.scalar(
                select(func.count())
                .select_from(InvestigationPlan)
                .where(
                    InvestigationPlan.project_id == original.project_id,
                    InvestigationPlan.context["repair_of"].astext == str(original.id),
                )
            )
            or 0
        )
        if attempts >= 3:
            raise ValueError(
                "Repair limit reached (three proposals); inspect prior validation outcomes"
            )
        config = Configuration.model_validate(run.settings)
        pc = ProjectResearchConfig.model_validate(run.provenance.get("project_config", {}))
        count = (
            await session.scalar(
                select(func.count())
                .select_from(InvestigationPlan)
                .where(InvestigationPlan.project_id == original.project_id)
            )
            or 0
        )
        repaired = InvestigationPlan(
            project_id=original.project_id,
            run_id=original.run_id,
            event_key=f"repair:{original.id}:{uuid.uuid4()}",
            stage=original.stage,
            version=count + 1,
            status="proposed",
            payload=validated.model_dump(mode="json"),
            context={"repair_of": str(original.id), "note": note},
        )
        # Always validate all transitions, references, budgets' task identities and DAG changes
        # in a savepoint, including proposals that will require human approval.
        nested = await session.begin_nested()
        session.add(repaired)
        await session.flush()
        await apply_plan(session, repaired, pc, config, human_approved=True)
        await nested.rollback()
        if validate_only:
            return {"valid": True, "paid_calls_executed": False, "applied": False}
        # Save a fresh proposal: no tentative application survives the validation rollback.
        proposal = InvestigationPlan(
            project_id=original.project_id,
            run_id=original.run_id,
            event_key=f"repair:{original.id}:{uuid.uuid4()}",
            stage=original.stage,
            version=count + 1,
            status="proposed",
            payload=validated.model_dump(mode="json"),
            context={"repair_of": str(original.id), "note": note},
        )
        session.add(proposal)
        await session.flush()
        prior_reviews = list(
            await session.scalars(
                select(HumanReview).where(
                    HumanReview.run_id == run.id, HumanReview.status == "pending"
                )
            )
        )
        for review in prior_reviews:
            if (
                review.context.get("rejected_plan_id") == str(original.id)
                or review.context.get("plan_id") == str(original.id)
                or review.context.get("repair_of") == str(original.id)
            ):
                review.status = "modified"
                review.resolution = {
                    "note": note,
                    "actor": "human",
                    "replacement_plan_id": str(proposal.id),
                    "approved": False,
                }
                review.resolved_at = datetime.now(UTC)
        review = HumanReview(
            project_id=original.project_id,
            run_id=run.id,
            review_key=f"plan:{proposal.id}",
            reason="Validated repair proposal requires explicit human review",
            context={"plan_id": str(proposal.id), "repair_of": str(original.id)},
            status="pending",
        )
        session.add(review)
        await session.flush()
        session.add(
            AuditEvent(
                project_id=original.project_id,
                run_id=run.id,
                actor="human",
                event="plan_repair_submitted",
                details={
                    "original_plan_id": str(original.id),
                    "plan_id": str(proposal.id),
                    "note": note,
                },
            )
        )
        return {
            "plan_id": str(proposal.id),
            "review_id": str(review.id),
            "status": "proposed",
            "paid_calls_executed": False,
        }


async def configure_recovery(
    database: Database, run_id: uuid.UUID, config: Configuration, note: str
) -> None:
    if not note.strip():
        raise ValueError("A configuration change explanation is required")
    async with database.transaction() as session:
        run = await session.get(ResearchRun, run_id)
        if run is None:
            raise ValueError("Unknown run")
        await TaskRepository(session, run.project_id).project_lock()
        if run.status not in {"review", "paused"} or run.active_started_at is not None:
            raise ValueError(
                "Configuration can change only while idle and paused or awaiting review"
            )
        old = Configuration.model_validate(run.settings)
        if (
            config.limits.max_cost != old.limits.max_cost
            or config.limits.task_cost != old.limits.task_cost
        ):
            raise ValueError(
                "Recovery configuration cannot change monetary limits; use an explicitly approved budget change"
            )
        run.settings = config.model_dump(mode="json")
        run.config_hash = config.fingerprint()
        session.add(
            AuditEvent(
                project_id=run.project_id,
                run_id=run.id,
                actor="human",
                event="run_recovery_configured",
                details={
                    "before": old.model_dump(mode="json"),
                    "after": run.settings,
                    "note": note,
                },
            )
        )


async def set_budget(
    database: Database,
    run_id: uuid.UUID,
    scope: str,
    amount: float,
    note: str,
    approve_increase: bool,
) -> None:
    import math
    from decimal import Decimal

    if (
        scope not in {"project", "run"}
        or not math.isfinite(amount)
        or amount <= 0
        or not note.strip()
    ):
        raise ValueError("Specify project/run scope, a positive finite limit and a note")
    async with database.transaction() as session:
        run = await session.get(ResearchRun, run_id)
        if run is None:
            raise ValueError("Unknown run")
        await TaskRepository(session, run.project_id).project_lock()
        if run.status not in {"review", "paused"} or run.active_started_at is not None:
            raise ValueError("Budget changes require an idle paused/review run")
        budget = await session.scalar(
            select(ResearchBudget).where(
                ResearchBudget.project_id == run.project_id,
                ResearchBudget.scope == scope,
                ResearchBudget.scope_id == (run.id if scope == "run" else run.project_id),
            )
        )
        if budget is None:
            raise ValueError("Budget record missing")
        target = Decimal(str(amount))
        if target > budget.limit and not approve_increase:
            raise ValueError("Increasing a budget requires --approve-increase")
        if target < budget.spent + budget.reserved:
            raise ValueError("Limit cannot be below existing expenditure and reservations")
        previous = budget.limit
        budget.limit = target
        if scope == "run":
            config = Configuration.model_validate(run.settings)
            config.limits.max_cost = amount
            run.settings = config.model_dump(mode="json")
            run.config_hash = config.fingerprint()
        session.add(
            AuditEvent(
                project_id=run.project_id,
                run_id=run.id,
                actor="human",
                event="budget_limit_changed",
                details={
                    "scope": scope,
                    "before": str(previous),
                    "after": str(target),
                    "spent_preserved": str(budget.spent),
                    "reserved_preserved": str(budget.reserved),
                    "note": note,
                },
            )
        )
