from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select

from research_engine.db.models import (
    AgentExecution,
    AuditEvent,
    Decision,
    DecisionEvidence,
    HumanReview,
    InvestigationPlan,
    ResearchProject,
    ResearchRun,
)
from research_engine.db.session import Database
from research_engine.documentation_config import DocumentationConfig
from research_engine.services.budgets import BudgetManager
from research_engine.services.documentation import enqueue_documentation, resolve_policy
from research_engine.services.tasks import TaskRepository, transition


async def resolve_review(
    database: Database,
    review_id: uuid.UUID,
    action: str,
    *,
    note: str,
    actor: str = "human",
    modification: str | None = None,
    investigation: str | None = None,
    investigation_task_id: uuid.UUID | None = None,
) -> None:
    if action not in {"approved", "rejected", "modified", "investigate"}:
        raise ValueError("Resolution must be approved, rejected, modified or investigate")
    if not note.strip():
        raise ValueError("A review resolution note is required")
    if action == "modified" and not modification:
        raise ValueError("Modification text is required")
    if action == "investigate" and not investigation and not investigation_task_id:
        raise ValueError("An investigation question is required")
    async with database.transaction() as session:
        review = await session.scalar(
            select(HumanReview).where(HumanReview.id == review_id).with_for_update()
        )
        if review is None or review.status != "pending":
            raise ValueError("Pending review not found")
        repo = TaskRepository(session, review.project_id)
        await repo.project_lock()
        run = await session.get(ResearchRun, review.run_id)
        assert run
        if review.context.get("source_policy_review"):
            if action not in {"approved", "rejected"}:
                raise ValueError("Source policy requires explicit approval or rejection")
            if run.active_started_at or await session.scalar(
                select(AgentExecution.id).where(AgentExecution.run_id == run.id).limit(1)
            ):
                raise ValueError(
                    "Source policy is frozen once execution begins; prepare an audited continuation"
                )
            from research_engine.config import Configuration, configuration_review_hash

            config = Configuration.model_validate(run.settings)
            if configuration_review_hash(config) != review.context["configuration_hash"]:
                raise ValueError("Source-policy proposal changed; prepare a new review")
            if action == "approved":
                for rule in config.acquisition.permissions:
                    rule.review_status = "trusted"
                run.settings = config.model_dump(mode="json")
                run.config_hash = config.fingerprint()
                run.status, run.stop_reason = "created", None
                session.add(
                    AuditEvent(
                        project_id=review.project_id,
                        run_id=run.id,
                        actor=actor,
                        event="source_policy_approved",
                        details={
                            "review_id": str(review.id),
                            "note": note,
                            "before_hash": review.context["configuration_hash"],
                            "after_hash": run.config_hash,
                            "business_approval": False,
                        },
                    )
                )
            else:
                # A rejected policy must not leave its retry eligible in another run.
                for task_id in run.provenance.get("scope_task_ids", []):
                    task = await repo.get(uuid.UUID(task_id))
                    if task.status == "pending":
                        task.status = "blocked"
                        task.provenance = {
                            **task.provenance,
                            "requires_recovery": True,
                            "source_policy_rejected": str(review.id),
                        }
        if review.context.get("uncertain_planning"):
            if action != "rejected":
                raise ValueError("Uncertain planning requires rejection; no automatic replay")
            await BudgetManager(session, review.project_id).settle(
                run.id,
                None,
                Decimal(review.context["allocation"]),
                Decimal(review.context["allocation"]),
                operation_key=review.context["uncertain_planning"],
                provider="unknown",
                cost_kind="estimated",
            )
        if review.context.get("plan_id"):
            from research_engine.config import Configuration
            from research_engine.project_config import ProjectResearchConfig
            from research_engine.services.strategy import apply_plan

            plan = await session.scalar(
                select(InvestigationPlan)
                .where(
                    InvestigationPlan.project_id == review.project_id,
                    InvestigationPlan.id == uuid.UUID(review.context["plan_id"]),
                )
                .with_for_update()
            )
            if plan is None or plan.status != "proposed":
                raise ValueError("Pending investigation plan not found")
            if action == "approved":
                await apply_plan(
                    session,
                    plan,
                    ProjectResearchConfig.model_validate(run.provenance.get("project_config", {})),
                    Configuration.model_validate(run.settings),
                    human_approved=True,
                )
            elif action == "modified":
                raise ValueError(
                    "Plan modification requires a new validated Director proposal; approve or reject this plan"
                )
            else:
                plan.status = "rejected"
            await enqueue_documentation(
                session,
                review.project_id,
                f"plan:{plan.id}:resolved",
                "research_milestone",
                run_id=run.id,
                payload={"milestone": "plan_resolved", "action": action},
            )
        if review.context.get("uncertain_operation"):
            task_id = uuid.UUID(review.context["task_id"])
            task = await repo.get(task_id)
            if action in {"approved", "modified"}:
                raise ValueError(
                    "Uncertain operations require rejection or an explicit new investigation; they cannot be marked completed without receipts"
                )
            # Conservatively charge ambiguous external work; do not rerun it automatically.
            await BudgetManager(session, review.project_id).settle(
                run.id,
                task.id,
                Decimal(str(task.provenance.get("reservation", task.estimated_cost))),
                Decimal(str(task.provenance.get("reservation", task.estimated_cost))),
                operation_key=f"{task.id}:attempt:{task.attempt_count}",
                provider="unknown",
                cost_kind="estimated",
            )
            transition(task, "cancelled")
        for change in review.context.get("proposed_actions", []):
            decision = await session.scalar(
                select(Decision).where(
                    Decision.id == uuid.UUID(change["decision_id"]),
                    Decision.project_id == review.project_id,
                )
            )
            if decision and decision.status == "proposed":
                if action == "approved":
                    decision.status = "approved"
                elif action == "modified":
                    # Human modifications are preserved as a new proposal version and approved explicitly here.
                    amended = Decision(
                        project_id=review.project_id,
                        logical_key=decision.logical_key,
                        version=decision.version + 1,
                        text=decision.text,
                        recommendation=modification or "",
                        alternatives=decision.alternatives,
                        criteria=decision.criteria,
                        affected_milestones=decision.affected_milestones,
                        details={**decision.details, "human_modified_from": str(decision.id)},
                        status="approved",
                    )
                    session.add(amended)
                    await session.flush()
                    references = list(
                        await session.scalars(
                            select(DecisionEvidence).where(
                                DecisionEvidence.project_id == review.project_id,
                                DecisionEvidence.decision_id == decision.id,
                            )
                        )
                    )
                    for reference in references:
                        session.add(
                            DecisionEvidence(
                                project_id=review.project_id,
                                decision_id=amended.id,
                                evidence_id=reference.evidence_id,
                                stance=reference.stance,
                            )
                        )
                    decision.status = "superseded"
                elif action == "rejected":
                    decision.status = "rejected"
        if action == "investigate" and investigation_task_id:
            target = await repo.get(investigation_task_id)
            if target.status != "pending" or target.provenance.get("superseded_by"):
                raise ValueError("Existing investigation must be an active pending project task")
        if action == "investigate" and not investigation_task_id:
            await repo.add(
                investigation or "",
                reason="human requested further investigation",
                estimated_cost=Decimal(str(run.settings["limits"]["task_cost"])),
            )
        review.status = action
        review.resolution = {
            "note": note,
            "actor": actor,
            "modification": modification,
            "investigation": investigation,
            "investigation_task_id": str(investigation_task_id) if investigation_task_id else None,
        }
        review.resolved_at = datetime.now(UTC)
        project = await session.get(ResearchProject, review.project_id)
        assert project
        policy = resolve_policy(
            DocumentationConfig.model_validate(run.settings.get("documentation", {})),
            project.settings,
        )
        if (
            review.context.get("proposed_actions")
            and "decision_resolved" in policy.strategic_milestones
        ):
            await enqueue_documentation(
                session,
                review.project_id,
                f"review:{review.id}:resolved",
                "decision_milestone",
                run_id=run.id,
                payload={
                    "milestone": "decision_resolved",
                    "review_id": str(review.id),
                    "action": action,
                },
            )
        if action == "rejected":
            run.status, run.stop_reason = "cancelled", "human_rejected"
            run.ended_at = datetime.now(UTC)
        session.add(
            AuditEvent(
                project_id=review.project_id,
                run_id=run.id,
                actor=actor,
                event="human_review_resolved",
                details={"review_id": str(review.id), "action": action, "note": note},
            )
        )
