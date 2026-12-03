"""Read-only acceptance proposal; separately authorized bounded diagnostic execution.

The diagnostic spends within the existing project's ceiling. It never replaces
an investigation, rewires dependencies or approves a business decision.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select, text

from research_engine.config import Configuration, Settings
from research_engine.db.models import (
    AuditEvent,
    ResearchBudget,
    ResearchProject,
    ResearchRun,
    ResearchTask,
)
from research_engine.db.session import Database
from research_engine.project_config import ProjectResearchConfig
from research_engine.providers.openai import StructuredProvider
from research_engine.services.acquisition import EvidenceAcquisition
from research_engine.services.budgets import BudgetManager
from research_engine.services.runtime import ActiveRunClock
from research_engine.services.tasks import TaskRepository
from research_engine.workers.base import WorkerResult
from research_engine.workers.synthetic import SyntheticWorker
from research_engine.workflow.engine import Engine


def fingerprint(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


async def acceptance_plan(
    database: Database,
    project_id: uuid.UUID,
    task_id: uuid.UUID,
    config: Configuration,
    *,
    budget: Decimal,
    languages: list[str],
    jurisdictions: list[str],
) -> dict[str, Any]:
    if not Decimal("0") < budget <= Decimal("5"):
        raise ValueError("A narrow acceptance budget must be explicit and no greater than $5")
    config = config.model_copy(deep=True)
    config.acquisition.enabled = True
    config.acquisition.scope.languages = languages
    config.acquisition.scope.jurisdictions = jurisdictions
    config.acquisition.max_rounds = 2
    config.acquisition.max_queries = 4
    config.acquisition.queries_per_round = 3
    config.acquisition.max_sources = 6
    config.acquisition.max_passages = 60
    config.acquisition.max_model_calls = 24
    config.acquisition.max_search_attempts = 1
    config.limits.max_cost = float(budget)
    config.limits.task_cost = float(budget)
    config.limits.max_seconds = 1800
    config.limits.concurrency = 1
    config = Configuration.model_validate(config.model_dump())
    async with database.transaction() as session:
        project = await session.get(ResearchProject, project_id)
        if not project:
            raise ValueError("Unknown project")
        task = await TaskRepository(session, project_id).get(task_id)
        pc = ProjectResearchConfig.model_validate(project.settings.get("research_config", {}))
        budget_row = await session.scalar(
            select(ResearchBudget).where(
                ResearchBudget.project_id == project_id, ResearchBudget.scope == "project"
            )
        )
        if not budget_row:
            raise ValueError("Existing project budget record required")
        source = {
            "project_id": str(project_id),
            "task_id": str(task_id),
            "question": task.text,
            "document_paths": project.settings.get("document_ids", []),
            "completion_criteria": task.completion_criteria,
            "evidence_requirements": task.provenance.get("evidence_requirements", []),
            "project_config": pc.model_dump(mode="json"),
        }
        count = int(
            await session.scalar(
                select(func.count())
                .select_from(ResearchTask)
                .where(ResearchTask.project_id == project_id)
            )
            or 0
        )
        available = budget_row.limit - budget_row.spent - budget_row.reserved
        permissions = pc.acquisition_permissions or config.acquisition.permissions
        missing = []
        if count >= config.limits.max_tasks:
            missing.append("Existing task ceiling leaves no diagnostic task slot")
        if available < budget:
            missing.append("Existing project budget cannot cover the diagnostic allocation")
        if not permissions:
            missing.append("Explicit project-approved source retention/quotation permission policy")
        if not languages or not jurisdictions:
            missing.append("Explicit language and jurisdiction scope")
        if any(
            "PENDING" in p.permission_basis.upper() or "REPLACE" in p.permission_basis.upper()
            for p in permissions
        ):
            missing.append(
                "Replace pending permission bases with reviewed source-specific permissions"
            )
        return {
            "kind": "evidence-acquisition-acceptance-v1",
            "source": source,
            "source_fingerprint": fingerprint(source),
            "config": config.model_dump(mode="json"),
            "config_hash": config.fingerprint(),
            "budget_usd": str(budget),
            "existing_project_limit": str(budget_row.limit),
            "existing_task_count": count,
            "task_limit": config.limits.max_tasks,
            "diagnostic_task_slots_required": 1,
            "available_project_budget": str(
                budget_row.limit - budget_row.spent - budget_row.reserved
            ),
            "paid_calls_executed": False,
            "requires_separate_approval": True,
            "missing_before_live": missing,
            "execution_scope": "One diagnostic task and new explicitly identified run inside the existing project budget; no original-task replacement or new business approval",
            "success_criteria": [
                "all requests bounded and accounted",
                "originals/passages have legal retention basis and immutable provenance",
                "references resolve to persistent registry IDs",
                "at least one material original-passage verification completes",
                "unmet investigation requirements remain partial",
                "no duplicate acquisition during synthesis",
                "no critic, analyst, Director or business-decision execution",
            ],
        }


async def run_acceptance(
    settings: Settings, manifest: dict[str, Any], *, allow_paid: bool = False
) -> dict[str, Any]:
    if not allow_paid:
        raise ValueError("Paid acceptance requires separate explicit --allow-paid approval")
    if manifest.get("kind") != "evidence-acquisition-acceptance-v1":
        raise ValueError("Unknown acceptance manifest")
    cfg = Configuration.model_validate(manifest["config"])
    if (
        cfg.fingerprint() != manifest["config_hash"]
        or fingerprint(manifest["source"]) != manifest["source_fingerprint"]
    ):
        raise ValueError("Acceptance manifest integrity mismatch")
    if manifest["missing_before_live"]:
        raise ValueError("Acceptance is not ready: " + "; ".join(manifest["missing_before_live"]))
    source = manifest["source"]
    pid = uuid.UUID(source["project_id"])
    budget = Decimal(manifest["budget_usd"])
    if (
        cfg.limits.max_cost != float(budget)
        or cfg.limits.task_cost != float(budget)
        or not Decimal("0") < budget <= 5
    ):
        raise ValueError("Acceptance budget/configuration mismatch")
    db = Database(settings.database_url)
    clock = None
    run = None
    task = None
    engine = None
    prepared = False
    connection = None
    lock_key = None
    lock_owned = False
    try:
        current = await acceptance_plan(
            db,
            pid,
            uuid.UUID(source["task_id"]),
            cfg,
            budget=budget,
            languages=cfg.acquisition.scope.languages,
            jurisdictions=cfg.acquisition.scope.jurisdictions,
        )
        if (
            current["source_fingerprint"] != manifest["source_fingerprint"]
            or current["config_hash"] != manifest["config_hash"]
            or current["missing_before_live"]
        ):
            raise ValueError(
                "Source question, methodology or permissions changed; prepare/review a new manifest"
            )
        engine = Engine(
            db, settings, cfg, SyntheticWorker(), StructuredProvider(cfg, settings.prompt_dir)
        )
        run = await engine.create_run(pid, mode="live")
        connection = await db.engine.connect()
        lock_key = int.from_bytes(hashlib.sha256(run.id.bytes).digest()[:8], "big", signed=True)
        lock_owned = bool(
            await connection.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": lock_key})
        )
        await connection.commit()
        if not lock_owned:
            raise ValueError("Acceptance run is already being driven by another process")
        async with db.transaction() as session:
            repo = TaskRepository(session, pid)
            await repo.project_lock()
            count = await session.scalar(
                select(func.count()).select_from(ResearchTask).where(ResearchTask.project_id == pid)
            )
            if int(count or 0) >= cfg.limits.max_tasks:
                raise ValueError(
                    "Existing project task ceiling leaves no room for a diagnostic task"
                )
            task = ResearchTask(
                project_id=pid,
                text=source["question"],
                canonical_key=fingerprint({"acceptance_run": str(run.id)}),
                completion_criteria=source["completion_criteria"],
                status="running",
                attempt_count=1,
                priority=0,
                information_value=0,
                estimated_cost=budget,
                reason="Explicitly authorized technical evidence-acquisition acceptance; no business recommendation",
                provenance={
                    "run_id": str(run.id),
                    "diagnostic_only": True,
                    "acceptance_of_task": source["task_id"],
                    "reservation": str(budget),
                    "evidence_requirements": source["evidence_requirements"],
                },
            )
            session.add(task)
            await session.flush()
            session.add(
                ResearchBudget(project_id=pid, scope="task", scope_id=task.id, limit=budget)
            )
            await session.flush()
            await BudgetManager(session, pid).reserve(run.id, task.id, budget)
            current_run = await session.get(ResearchRun, run.id)
            assert current_run
            current_run.status = "running"
            current_run.wave = 1
            current_run.provenance = {
                **current_run.provenance,
                "technical_acceptance": {
                    "manifest_hash": fingerprint(manifest),
                    "source_task_id": source["task_id"],
                    "separate_approval": True,
                    "no_business_approval": True,
                },
            }
            session.add(
                AuditEvent(
                    project_id=pid,
                    run_id=run.id,
                    task_id=task.id,
                    actor="human",
                    event="acquisition_acceptance_authorized",
                    details={"budget": str(budget), "manifest_hash": fingerprint(manifest)},
                )
            )
        prepared = True
        clock = ActiveRunClock(db, run.id)
        engine.clocks[run.id] = clock
        await clock.start()
        pc = ProjectResearchConfig.model_validate(source["project_config"])
        brief = {
            "question": source["question"],
            "completion_criteria": source["completion_criteria"],
            "evidence_requirements": source["evidence_requirements"],
            "methodology": pc.methodology.model_dump(),
            "evidence_policy": pc.evidence_policy.model_dump(),
            "agent_instructions": pc.agent_instructions.get("researcher", ""),
            "background_status": "All backgrounds are provisional",
        }
        outcome = await EvidenceAcquisition(engine, pid, run.id, task.id).run(
            brief, source["document_paths"], pc
        )
        async with db.transaction() as session:
            row = await TaskRepository(session, pid).get(task.id)
            row.status = (
                "deferred"  # A diagnostic is never rescheduled as a business investigation.
            )
            row.provenance = {
                **row.provenance,
                "acquisition_coverage": outcome.coverage,
                "diagnostic_processing_complete": True,
            }
            await engine._settle(session, pid, run.id, row, 1, outcome.result)
            current_run = await session.get(ResearchRun, run.id)
            assert current_run
            current_run.status = "completed"
            current_run.stop_reason = (
                "technical_acceptance_complete"
                if outcome.complete
                else "technical_acceptance_partial"
            )
        return {
            "project_id": str(pid),
            "diagnostic_run_id": str(run.id),
            "diagnostic_task_id": str(task.id),
            "coverage": outcome.coverage,
            "report_available": bool(outcome.result.report),
            "original_task_unchanged": True,
            "business_decisions_approved": False,
        }
    except Exception as exc:
        # A failed local preparation must never leave a phantom active run. If
        # dispatch started, retain its receipts/unknown exposure through settlement.
        if run is not None and (connection is None or lock_owned):
            async with db.transaction() as session:
                if prepared and task is not None and engine is not None:
                    row = await TaskRepository(session, pid).get(task.id)
                    await engine._settle(
                        session,
                        pid,
                        run.id,
                        row,
                        1,
                        WorkerResult(
                            report="",
                            status="failed",
                            provider="evidence-first",
                            usage={"usage_complete": False, "worker_total_cost_complete": True},
                        ),
                    )
                    row.status = "deferred"
                    row.error = f"Technical acceptance stopped: {type(exc).__name__}"
                current_run = await session.get(ResearchRun, run.id)
                if current_run:
                    current_run.status = "failed"
                    current_run.stop_reason = "technical_acceptance_failed"
        raise
    finally:
        if clock:
            await clock.pause()
        if connection is not None:
            try:
                if lock_owned:
                    await connection.execute(
                        text("SELECT pg_advisory_unlock(:key)"), {"key": lock_key}
                    )
                    await connection.commit()
            finally:
                await connection.close()
        await db.close()
