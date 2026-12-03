"""Native history-preserving research-only continuation; setup never calls a provider."""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select

from research_engine.agents.schemas import StrategicPlan, TaskChange
from research_engine.config import Configuration, Settings, configuration_review_hash
from research_engine.db.models import (
    AgentExecution,
    AuditEvent,
    HumanReview,
    InvestigationPlan,
    ResearchBudget,
    ResearchProject,
    ResearchRun,
    ResearchTask,
)
from research_engine.db.session import Database
from research_engine.providers.openai import StructuredProvider
from research_engine.services.budgets import BudgetManager
from research_engine.services.tasks import TaskRepository
from research_engine.workers.synthetic import SyntheticWorker
from research_engine.workflow.engine import Engine


async def prepare_continuation(
    db: Database,
    settings: Settings,
    project_id: uuid.UUID,
    source_id: uuid.UUID,
    config: Configuration,
    *,
    note: str,
    apply: bool = False,
) -> dict[str, Any]:
    config = Configuration.model_validate(config.model_dump())
    if not note.strip() or not config.workflow.research_only or not config.acquisition.enabled:
        raise ValueError(
            "An explicit explanation and evidence-first research-only configuration are required"
        )
    if not config.acquisition.permissions:
        raise ValueError("Provide the reviewable trusted source policy")
    async with db.transaction() as session:
        repo = TaskRepository(session, project_id)
        await repo.project_lock()
        project = await session.get(ResearchProject, project_id)
        if project and project.settings.get("research_config", {}).get("acquisition_permissions"):
            raise ValueError(
                "Project source-policy overrides must be reviewed before using a run-level proposal"
            )
        source = await repo.get(source_id)
        prior = await session.scalar(
            select(ResearchRun).where(
                ResearchRun.project_id == project_id,
                ResearchRun.provenance["continuation_source_task_id"].astext == str(source_id),
            )
        )
        if prior:
            proposed = config.model_copy(deep=True)
            recorded = Configuration.model_validate(prior.settings)
            for policy in [proposed, recorded]:
                for rule in policy.acquisition.permissions:
                    rule.review_status = "pending"
            if configuration_review_hash(proposed) != configuration_review_hash(recorded):
                raise ValueError("An existing continuation has different frozen settings")
            review = await session.scalar(
                select(HumanReview).where(
                    HumanReview.run_id == prior.id, HumanReview.review_key == "source-policy"
                )
            )
            return {
                "run_id": str(prior.id),
                "review_id": str(review.id) if review else None,
                "task_id": next(iter(prior.provenance.get("scope_task_ids", [])), None),
                "status": prior.status,
                "existing": True,
                "paid_calls_executed": False,
                "resume_command": f".venv/bin/research-engine run resume {prior.id}",
            }
        if source.status not in {
            "blocked",
            "failed",
            "completed",
            "deferred",
        } or source.provenance.get("superseded_by"):
            raise ValueError("The original investigation must be idle, unresolved and unsuperseded")
        parent_id = source.provenance.get("run_id")
        parent = await session.get(ResearchRun, uuid.UUID(parent_id)) if parent_id else None
        if (
            not parent
            or parent.status not in {"completed", "failed", "cancelled"}
            or parent.active_started_at
        ):
            raise ValueError("A linked continuation requires a terminal, idle parent run")
        if await session.scalar(
            select(AgentExecution.id)
            .where(AgentExecution.run_id == parent.id, AgentExecution.status == "started")
            .limit(1)
        ):
            raise ValueError("Reconcile uncertain parent operations before continuation")
        count = int(
            await session.scalar(
                select(func.count())
                .select_from(ResearchTask)
                .where(ResearchTask.project_id == project_id)
            )
            or 0
        )
        if count + 1 > config.limits.max_tasks:
            raise ValueError("The genuine retry exceeds the project task ceiling")
        budget = await session.scalar(
            select(ResearchBudget).where(
                ResearchBudget.project_id == project_id, ResearchBudget.scope == "project"
            )
        )
        amount = Decimal(str(config.limits.task_cost))
        if (
            not budget
            or min(
                budget.limit - budget.spent - budget.reserved, Decimal(str(config.limits.max_cost))
            )
            < amount
        ):
            raise ValueError(
                "The investigation allocation does not fit existing project/run limits"
            )
        initial = await session.scalar(
            select(InvestigationPlan)
            .where(
                InvestigationPlan.project_id == project_id,
                InvestigationPlan.stage == "initial",
                InvestigationPlan.status == "applied",
            )
            .order_by(InvestigationPlan.created_at.desc())
        )
        if not initial:
            raise ValueError("An existing approved initial research plan is required")
        preview = {
            "project_id": str(project_id),
            "source_task_id": str(source_id),
            "parent_run_id": str(parent.id),
            "task_count_before": count,
            "task_count_after": count + 1,
            "project_limit": str(budget.limit),
            "allocation": str(amount),
            "available_after_allocation": str(
                budget.limit - budget.spent - budget.reserved - amount
            ),
            "research_only": True,
            "paid_calls_executed": False,
            "applied": False,
        }
        if not apply:
            return preview
        parent_uuid, initial_uuid, initial_payload = parent.id, initial.id, initial.payload
    config = config.model_copy(deep=True)
    # Approval of operational settings is separate from review of the source policy.
    for permission in config.acquisition.permissions:
        permission.review_status = "pending"
    engine = Engine(
        db, settings, config, SyntheticWorker(), StructuredProvider(config, settings.prompt_dir)
    )
    run = await engine.create_run(project_id, mode="live")
    try:
        async with db.transaction() as session:
            repo = TaskRepository(session, project_id)
            await repo.project_lock()
            if len(await repo.list()) + 1 > config.limits.max_tasks:
                raise ValueError("Task count changed; revalidate continuation")
            retry = await repo.retry(source_id, note, amount)
            retry.provenance = {
                **retry.provenance,
                "approved_allocation": str(amount),
                "technical_continuation": str(run.id),
            }
            session.add(
                ResearchBudget(project_id=project_id, scope="task", scope_id=retry.id, limit=amount)
            )
            await session.flush()
            # Verify the full allocation atomically, then release the preview
            # reservation. No money is held during source-policy/human waiting.
            reserve_check = await session.begin_nested()
            await BudgetManager(session, project_id).reserve(run.id, retry.id, amount)
            await reserve_check.rollback()
            current = await session.get(ResearchRun, run.id)
            assert current
            current.status = "review"
            current.stop_reason = "source_policy_review_required"
            current.provenance = {
                **current.provenance,
                "continuation_source_task_id": str(source_id),
                "continuation_of": str(parent_uuid),
                "reused_initial_plan_id": str(initial_uuid),
                "scope_task_ids": [str(retry.id)],
                "operational_approval": {"note": note, "business_approval": False},
                "export_directory": str(
                    (settings.artifact_dir / str(run.id) / "research-only").resolve()
                ),
            }
            version = int(
                await session.scalar(
                    select(func.count())
                    .select_from(InvestigationPlan)
                    .where(InvestigationPlan.project_id == project_id)
                )
                or 0
            )
            session.add(
                InvestigationPlan(
                    project_id=project_id,
                    run_id=run.id,
                    event_key=f"{run.id}:initial",
                    stage="initial",
                    version=version + 1,
                    status="applied",
                    payload=initial_payload,
                    context={"reused_initial_plan_id": str(initial_uuid)},
                    applied_changes={"scope_reused": True, "new_business_approval": False},
                )
            )
            plan = StrategicPlan(
                strategy="Continue the original question with evidence-first factual research only",
                rationale=note,
                task_changes=[TaskChange(task_id=str(source_id), action="retry", rationale=note)],
            )
            session.add(
                InvestigationPlan(
                    project_id=project_id,
                    run_id=run.id,
                    event_key=f"{run.id}:technical",
                    stage="technical_research_continuation",
                    version=version + 2,
                    status="applied",
                    payload=plan.model_dump(mode="json"),
                    context={"operator_authorized": True},
                    applied_changes={
                        "genuine_retry_id": str(retry.id),
                        "historical_counters_reset": False,
                    },
                )
            )
            review = HumanReview(
                project_id=project_id,
                run_id=run.id,
                review_key="source-policy",
                reason="Review source access, processing, quotation, retention and redistribution policy. Approval authorizes source policy only, not spending or business recommendations.",
                context={
                    "source_policy_review": True,
                    "configuration_hash": configuration_review_hash(config),
                    "permissions": [
                        p.model_dump(mode="json") for p in config.acquisition.permissions
                    ],
                    "proposed_actions": [],
                },
            )
            session.add(review)
            session.add(
                AuditEvent(
                    project_id=project_id,
                    run_id=run.id,
                    task_id=retry.id,
                    actor="human",
                    event="research_continuation_prepared",
                    details={
                        "parent_run_id": str(parent_uuid),
                        "source_task_id": str(source_id),
                        "note": note,
                        "project_budget_unchanged": True,
                        "paid_calls_executed": False,
                    },
                )
            )
            await session.flush()
            return {
                **preview,
                "applied": True,
                "run_id": str(run.id),
                "task_id": str(retry.id),
                "review_id": str(review.id),
                "review_command": f'.venv/bin/research-engine review resolve {review.id} approved --note "Reviewed source policy and its stated exclusions"',
                "resume_command": f".venv/bin/research-engine run resume {run.id}",
                "status": "review",
                "active_reservations": "0",
            }
    except Exception:
        async with db.transaction() as session:
            failed = await session.get(ResearchRun, run.id)
            if failed:
                failed.status, failed.stop_reason = "cancelled", "continuation_preparation_failed"
        raise
