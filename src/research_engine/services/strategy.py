"""Transactional application of Director proposals to the persisted investigation DAG."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from research_engine.agents.schemas import CompletionProposal, StrategicPlan
from research_engine.config import Configuration
from research_engine.db.models import (
    AuditEvent,
    Decision,
    HumanReview,
    InvestigationPlan,
    ResearchObjective,
    ResearchRun,
    ResearchTaskDependency,
    TaskRevision,
)
from research_engine.db.session import Database
from research_engine.project_config import ProjectResearchConfig
from research_engine.services.assessments import challenge_claims, evaluate_assessment
from research_engine.services.domains import assign_domains, ensure_domain
from research_engine.services.reporting import row_dict
from research_engine.services.tasks import TaskRepository, transition, valid_actions


async def apply_plan(
    session: AsyncSession,
    record: InvestigationPlan,
    project_config: ProjectResearchConfig,
    config: Configuration,
    *,
    human_approved: bool = False,
) -> None:
    if record.status == "applied":
        return
    plan = StrategicPlan.model_validate(record.payload)
    if (plan.new_objectives or plan.decision_changes) and not human_approved:
        raise ValueError("Material objective or decision changes require human approval")
    repo = TaskRepository(session, record.project_id)
    await repo.project_lock()
    objectives = {
        o.provenance.get("key", str(o.id)): o
        for o in await session.scalars(
            select(ResearchObjective).where(ResearchObjective.project_id == record.project_id)
        )
    }
    decisions = {
        d.logical_key: d
        for d in await session.scalars(
            select(Decision)
            .where(Decision.project_id == record.project_id)
            .order_by(Decision.version)
        )
    }
    for seed in plan.new_objectives:
        if len({c.key for c in seed.acceptance_criteria}) != len(seed.acceptance_criteria):
            raise ValueError("Duplicate objective acceptance criterion key")
        if seed.key in objectives:
            raise ValueError("New objective key already exists")
        objective = ResearchObjective(
            project_id=record.project_id,
            text=seed.text,
            status="uninvestigated",
            acceptance_criteria="; ".join(c.text for c in seed.acceptance_criteria),
            provenance={
                "key": seed.key,
                "acceptance_criteria": [c.model_dump() for c in seed.acceptance_criteria],
                "human_approved_plan": str(record.id),
            },
        )
        session.add(objective)
        await session.flush()
        objectives[seed.key] = objective
    if len(plan.questions) > project_config.planning.max_plan_tasks:
        raise ValueError("Plan exceeds configured question limit")
    from research_engine.db.models import ResearchDomain

    existing_domains = list(
        await session.scalars(
            select(ResearchDomain).where(ResearchDomain.project_id == record.project_id)
        )
    )
    names = {d.name for d in existing_domains} | {d.name for d in plan.domains}
    if len(names) > project_config.planning.max_domains:
        raise ValueError("Plan exceeds domain limit")
    if any(name not in names for q in plan.questions for name in q.domains):
        raise ValueError("Question references an undeclared domain")
    for domain in plan.domains:
        row = await ensure_domain(session, record.project_id, domain.name)
        row.provenance = {
            **row.provenance,
            "discovery_plan": str(record.id),
            "rationale": domain.rationale,
        }
    questions: dict[str, Any] = {}
    created: list[str] = []
    snapshots: dict[uuid.UUID, dict[str, Any]] = {}
    tasks = await repo.list()
    for q in plan.questions:
        if q.key in questions:
            raise ValueError("Duplicate plan question key")
        if set(q.objective_keys) - objectives.keys() or set(q.decision_keys) - decisions.keys():
            raise ValueError("Question references unknown objective or decision")
        if len(tasks) + len(created) >= config.limits.max_tasks:
            raise ValueError("Plan exceeds project task limit")
        domains = [(await ensure_domain(session, record.project_id, name)).id for name in q.domains]
        task, added = await repo.add(
            q.text,
            priority=q.priority,
            information_value=q.information_value,
            reason=q.reason,
            completion_criteria=q.completion_criteria,
            estimated_cost=Decimal(str(config.limits.task_cost)),
            domain_ids=domains or None,
            objective_id=objectives[q.objective_keys[0]].id if q.objective_keys else None,
            decision_id=decisions[q.decision_keys[0]].id if q.decision_keys else None,
        )
        snapshots.setdefault(task.id, {"before": None if added else row_dict(task)})
        task.provenance = {
            **task.provenance,
            "objective_ids": sorted(
                set(task.provenance.get("objective_ids", []))
                | {str(objectives[k].id) for k in q.objective_keys}
            ),
            "decision_keys": sorted(
                set(task.provenance.get("decision_keys", [])) | set(q.decision_keys)
            ),
            "evidence_requirements": q.evidence_requirements,
            "expected_contribution": q.expected_contribution,
            "plan_id": str(record.id),
        }
        questions[q.key] = task
        if added:
            created.append(str(task.id))
    for q in plan.questions:
        task = questions[q.key]
        for prerequisite in q.depends_on:
            identifier = (
                questions[prerequisite].id if prerequisite in questions else uuid.UUID(prerequisite)
            )
            await repo.depend(task.id, identifier)
    for change in plan.task_changes:
        task = await repo.get(uuid.UUID(change.task_id))
        if change.action not in valid_actions(task.status):
            raise ValueError(
                f"Invalid action {change.action} for task {task.id} in state {task.status}; allowed: {valid_actions(task.status)}"
            )
        snapshots.setdefault(
            task.id,
            {
                "before": row_dict(task),
                "dependencies_before": [
                    str(x)
                    for x in await session.scalars(
                        select(ResearchTaskDependency.prerequisite_id).where(
                            ResearchTaskDependency.project_id == record.project_id,
                            ResearchTaskDependency.task_id == task.id,
                        )
                    )
                ],
            },
        )
        if change.action == "retry":
            if len(await repo.list()) >= config.limits.max_tasks:
                raise ValueError("Retry exceeds project task limit")
            replacement = await repo.retry(
                task.id, change.rationale, Decimal(str(config.limits.task_cost))
            )
            created.append(str(replacement.id))
        elif change.action == "assign_domains":
            if not change.domains or set(change.domains) - names:
                raise ValueError("Domain reassignment requires declared project domains")
            assigned = [
                (await ensure_domain(session, record.project_id, name)).id
                for name in change.domains
            ]
            await assign_domains(session, record.project_id, task.id, assigned)
            task.version += 1
        elif change.action == "reopen":
            if task.status not in {"completed", "blocked", "deferred"}:
                raise ValueError("Only completed, blocked or deferred tasks can reopen")
            transition(task, "pending")
            task.attempt_count = 0
            task.provenance = {
                **task.provenance,
                "investigation_epoch": task.provenance.get("investigation_epoch", 0) + 1,
                "knowledge_committed": False,
                "evidence_ids": [],
                "assessment_state": "uninvestigated",
            }
            from research_engine.db.models import ResearchQuestion

            if task.question_id:
                question = await session.get(ResearchQuestion, task.question_id)
                assert question
                question.status = "uninvestigated"
        elif change.action in {"cancel", "defer", "duplicate"}:
            if task.status not in {"pending", "failed", "blocked", "deferred"}:
                raise ValueError("Cannot obsolete an active or completed investigation")
            if change.action == "duplicate":
                if not change.duplicate_of or uuid.UUID(change.duplicate_of) == task.id:
                    raise ValueError("Duplicate must reference another project task")
                target = await repo.get(uuid.UUID(change.duplicate_of))
                task.provenance = {**task.provenance, "duplicate_of": str(target.id)}
                from research_engine.db.models import ResearchTaskDomain

                domains = list(
                    await session.scalars(
                        select(ResearchTaskDomain.domain_id).where(
                            ResearchTaskDomain.project_id == record.project_id,
                            ResearchTaskDomain.task_id.in_([target.id, task.id]),
                        )
                    )
                )
                await assign_domains(session, record.project_id, target.id, list(set(domains)))
            transition(task, "deferred" if change.action == "defer" else "cancelled")
            from research_engine.db.models import ResearchQuestion

            if task.question_id:
                question = await session.get(ResearchQuestion, task.question_id)
                assert question
                question.status = (
                    "deferred"
                    if change.action == "defer"
                    else "superseded"
                    if change.action == "duplicate"
                    else "cancelled"
                )
        elif change.action == "reprioritise":
            if task.status not in {"pending", "failed", "deferred"}:
                raise ValueError("Only backlog tasks can be reprioritised")
            task.priority = change.priority
            task.version += 1
        elif change.action == "dependencies":
            if task.status != "pending":
                raise ValueError("Only pending task dependencies can change")
            await session.execute(
                delete(ResearchTaskDependency).where(
                    ResearchTaskDependency.project_id == record.project_id,
                    ResearchTaskDependency.task_id == task.id,
                )
            )
            for dependency in change.depends_on:
                await repo.depend(
                    task.id,
                    questions[dependency].id if dependency in questions else uuid.UUID(dependency),
                )
        task.reason = change.rationale
    for identifier in plan.decision_changes:
        decision = await session.scalar(
            select(Decision).where(
                Decision.project_id == record.project_id, Decision.id == uuid.UUID(identifier)
            )
        )
        if decision is None or decision.status != "approved":
            raise ValueError("Decision reconsideration requires an approved project decision")
        decision.details = {
            **decision.details,
            "requires_reconsideration": True,
            "human_reviewed_plan": str(record.id),
        }
    await challenge_claims(session, record.project_id, plan.challenged_claim_ids, plan.rationale)
    seen = set()
    order = {"question": 0, "task": 0, "objective": 1, "decision": 2, "deliverable": 3}
    for proposal in sorted(plan.assessments, key=lambda p: order[p.target_type]):
        key = (proposal.target_type, proposal.target_id)
        if key in seen:
            raise ValueError("Duplicate completion assessment")
        seen.add(key)
        await evaluate_assessment(
            session, record.project_id, record.run_id, record.event_key, proposal, project_config
        )
    # Omitted coverage is an explicit gap, never implicit success.
    for task in await repo.list():
        if (
            task.status == "completed"
            and ("task", str(task.id)) not in seen
            and task.provenance.get("assessment_state") != "addressed"
        ):
            await evaluate_assessment(
                session,
                record.project_id,
                record.run_id,
                record.event_key,
                CompletionProposal(
                    target_type="task",
                    target_id=str(task.id),
                    state="evidence_insufficient",
                    rationale="Director supplied no complete criterion-by-criterion evidence assessment for this completed worker investigation",
                ),
                project_config,
            )
    for objective in objectives.values():
        if ("objective", str(objective.id)) not in seen and objective.status != "addressed":
            state = (
                objective.status
                if objective.status
                in {"contradictory_evidence", "blocked", "requires_human_investigation"}
                else "evidence_insufficient"
                if any(t.status == "completed" for t in await repo.list())
                else "uninvestigated"
            )
            await evaluate_assessment(
                session,
                record.project_id,
                record.run_id,
                record.event_key,
                CompletionProposal.model_validate(
                    {
                        "target_type": "objective",
                        "target_id": str(objective.id),
                        "state": state,
                        "rationale": "Acceptance criteria lack a complete evidence-backed coverage assessment; additional investigation or human review remains necessary",
                    }
                ),
                project_config,
            )
    for decision in decisions.values():
        if ("decision", str(decision.id)) not in seen and decision.details.get(
            "readiness"
        ) != "addressed":
            await evaluate_assessment(
                session,
                record.project_id,
                record.run_id,
                record.event_key,
                CompletionProposal(
                    target_type="decision",
                    target_id=str(decision.id),
                    state="evidence_insufficient",
                    rationale="Strategic decision evidence requirements remain unassessed or incomplete",
                ),
                project_config,
            )
    for deliverable in project_config.required_deliverables:
        if ("deliverable", deliverable.key) not in seen:
            await evaluate_assessment(
                session,
                record.project_id,
                record.run_id,
                record.event_key,
                CompletionProposal(
                    target_type="deliverable",
                    target_id=deliverable.key,
                    state="evidence_insufficient",
                    rationale="Document generation does not demonstrate mandatory deliverable research coverage",
                ),
                project_config,
            )
    for task_id, snapshot in snapshots.items():
        snapshot["after"] = row_dict(await repo.get(task_id))
        snapshot["dependencies_after"] = [
            str(x)
            for x in await session.scalars(
                select(ResearchTaskDependency.prerequisite_id).where(
                    ResearchTaskDependency.project_id == record.project_id,
                    ResearchTaskDependency.task_id == task_id,
                )
            )
        ]
        session.add(
            TaskRevision(
                project_id=record.project_id,
                task_id=task_id,
                event_key=record.event_key,
                rationale=plan.rationale,
                snapshot=snapshot,
            )
        )
    record.status = "applied"
    record.applied_changes = {
        "created_tasks": created,
        "task_changes": [c.model_dump() for c in plan.task_changes],
        "human_approved": human_approved,
    }
    session.add(
        AuditEvent(
            project_id=record.project_id,
            run_id=record.run_id,
            actor="director",
            event="strategy_applied",
            details={"plan_id": str(record.id), "rationale": plan.rationale},
        )
    )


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
