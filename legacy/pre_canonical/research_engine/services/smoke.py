"""Explicit, budget-scoped paid smoke tests. Planning never calls a provider."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import select

from research_engine.agents.schemas import Verification
from research_engine.config import Configuration, Settings
from research_engine.db.models import (
    AuditEvent,
    Evidence,
    ResearchProject,
    ResearchRun,
    ResearchTask,
)
from research_engine.db.session import Database
from research_engine.providers.openai import StructuredProvider
from research_engine.services.budgets import BudgetManager
from research_engine.services.runtime import ActiveRunClock
from research_engine.services.tasks import TaskRepository, transition
from research_engine.workers.base import WorkerResult
from research_engine.workers.gpt_researcher import GPTResearcherWorker
from research_engine.workflow.engine import Engine

SmokeStage = Literal["connectivity", "retrieval"]
STAGE_LIMITS = {"connectivity": Decimal("5"), "retrieval": Decimal("10")}
SMOKE_QUESTION = "Using official Python documentation, what does asyncio.run() do, and what restriction applies when another event loop is running in the same thread? Extract an exact short original passage. This is a software infrastructure test."


def smoke_configuration(config: Configuration, stage: SmokeStage, budget: Decimal) -> Configuration:
    if stage not in STAGE_LIMITS or not Decimal("0") < budget <= STAGE_LIMITS[stage]:
        raise ValueError("Smoke budget must be positive and within the proposed stage ceiling")
    result = config.model_copy(deep=True)
    result.limits.max_cost = float(budget)
    result.limits.task_cost = float(budget)
    result.limits.max_tasks = 1
    result.limits.max_waves = 1
    result.limits.max_followups = 0
    result.limits.max_depth = 1
    result.limits.max_retries = 0
    result.limits.concurrency = 1
    result.limits.max_seconds = 600
    result.workflow.require_human_review = False
    result.workflow.verification_passes = 1
    for model in result.models.values():
        model.retries = 0
        model.max_context_chars = 60000
    result.agents["verifier_secondary"] = result.agents["critic"]
    result.research.mode = "standard"
    result.research.depth = 1
    result.research.breadth = 1
    result.research.max_iterations = 1
    result.research.max_search_results = 2
    result.research.allowed_domains = ["docs.python.org"]
    result.research.source_urls = []
    result.research.document_paths = []
    result.research.source = "web"
    result.research.timeout = 300
    # Enabled only in the derived, explicitly authorized retrieval smoke execution.
    result.research.allow_unrestricted_worker_network = stage == "retrieval"
    return Configuration.model_validate(result.model_dump())


def smoke_plan(config: Configuration, stage: SmokeStage, budget: Decimal) -> dict[str, Any]:
    derived = smoke_configuration(config, stage, budget)
    return {
        "stage": stage,
        "profile": derived.execution_profile,
        "budget_usd": str(budget),
        "paid_calls_executed": False,
        "providers": sorted(
            {derived.models[derived.agents[r]].provider for r in ("verifier", "verifier_secondary")}
        ),
        "question": SMOKE_QUESTION
        if stage == "retrieval"
        else "Literal structured output over a synthetic passage",
        "limits": derived.limits.model_dump(),
        "premium_escalation": False,
        "upstream_hard_billing_cap": False,
    }


async def run_smoke(
    settings: Settings,
    config: Configuration,
    stage: SmokeStage,
    budget: Decimal,
    *,
    allow_paid: bool,
) -> dict[str, Any]:
    if not allow_paid:
        raise ValueError("Paid smoke execution requires --allow-paid and an explicit stage budget")
    config = smoke_configuration(config, stage, budget)
    for role in (
        "verifier",
        "verifier_secondary",
        "researcher",
        "extractor",
        "director",
        "analyst",
        "synthesis",
    ):
        profile = config.models[config.agents[role]]
        profile.key()
        if profile.requires_approval:
            raise ValueError("Premium models are excluded from smoke tests")
    if stage == "retrieval":
        import os

        if not os.getenv(config.search.api_key_env, "").strip():
            raise ValueError(f"Missing search credential: {config.search.api_key_env}")
    database = Database(settings.database_url)
    clock: ActiveRunClock | None = None
    try:
        async with database.transaction() as session:
            project = ResearchProject(
                name=f"Paid {stage} infrastructure smoke {uuid.uuid4()}",
                settings={
                    "research_config": {
                        "planning": {
                            "enabled": False,
                            "objectives_as_tasks": True,
                            "wave_planning": False,
                        }
                    }
                },
                description="Software documentation connectivity test; no agricultural research",
            )
            session.add(project)
            await session.flush()
            task, _ = await TaskRepository(session, project.id).add(
                SMOKE_QUESTION
                if stage == "retrieval"
                else "Validate two-provider structured output against a synthetic passage",
                estimated_cost=budget,
                reason="Explicitly authorized staged paid smoke test",
            )
        engine = Engine(
            database,
            settings,
            config,
            GPTResearcherWorker(config),
            StructuredProvider(config, settings.prompt_dir),
        )
        run = await engine.create_run(project.id)
        async with database.transaction() as session:
            session.add(
                AuditEvent(
                    project_id=project.id,
                    run_id=run.id,
                    actor="human",
                    event="paid_smoke_authorized",
                    details={"stage": stage, "budget_usd": str(budget), "premium": False},
                )
            )
        if stage == "retrieval":
            await engine.invoke(run.id)
            async with database.transaction() as session:
                persisted = await session.get(ResearchTask, task.id)
                evidence = list(
                    await session.scalars(
                        select(Evidence.id).where(
                            Evidence.project_id == project.id,
                            Evidence.verification_status == "verified",
                        )
                    )
                )
                if persisted is None or persisted.status != "completed" or not evidence:
                    raise ValueError(
                        f"Retrieval smoke did not persist verified evidence; inspect run {run.id}"
                    )
            return {
                "project_id": str(project.id),
                "run_id": str(run.id),
                "stage": stage,
                "verified_evidence": len(evidence),
                "status": "passed",
            }
        # Connectivity uses the structured-operation path directly rather than invoke.
        clock = ActiveRunClock(database, run.id)
        engine.clocks[run.id] = clock
        await clock.start()
        state: Any = {
            "project_id": str(project.id),
            "run_id": str(run.id),
            "selected": [],
            "route": "schedule",
        }
        await engine._load(state)
        selection = await engine._schedule(state)
        if str(task.id) not in selection["selected"]:
            raise ValueError("Connectivity smoke could not reserve its allocation")
        try:
            for role in ("verifier", "verifier_secondary"):
                result = await engine.agent(
                    project.id,
                    run.id,
                    task.id,
                    f"smoke:{role}",
                    role,
                    Verification,
                    {
                        "claim": "The synthetic fixture has exactly one item.",
                        "original": "The synthetic fixture has exactly one item.",
                        "excerpt": "The synthetic fixture has exactly one item.",
                        "stance": "supporting",
                    },
                )
                if not (
                    result.supported
                    and result.scope_matches
                    and result.time_matches
                    and result.jurisdiction_matches
                ):
                    raise ValueError(
                        "Structured smoke response rejected its synthetic original passage"
                    )
            async with database.transaction() as session:
                task_row = await TaskRepository(session, project.id).get(task.id)
                await engine._settle(
                    session,
                    project.id,
                    run.id,
                    task_row,
                    1,
                    WorkerResult(
                        report="Connectivity only",
                        provider="connectivity",
                        estimated_cost=0,
                        actual_cost=0,
                        usage={"worker_total_cost_complete": True},
                    ),
                )
                transition(task_row, "completed")
                run_row = await session.get(ResearchRun, run.id)
                assert run_row
                run_row.status, run_row.stop_reason, run_row.ended_at = (
                    "completed",
                    "smoke_connectivity_complete",
                    datetime.now(UTC),
                )
        except Exception:
            async with database.transaction() as session:
                await BudgetManager(session, project.id).settle(
                    run.id,
                    task.id,
                    budget,
                    budget,
                    operation_key=f"{task.id}:attempt:1",
                    provider="unknown",
                    cost_kind="estimated",
                )
                task_row = await TaskRepository(session, project.id).get(task.id)
                task_row.status = "failed"
                run_row = await session.get(ResearchRun, run.id)
                assert run_row
                run_row.status, run_row.stop_reason = "failed", "smoke_failed"
            raise
        return {
            "project_id": str(project.id),
            "run_id": str(run.id),
            "stage": stage,
            "providers_checked": 2,
            "status": "passed",
        }
    finally:
        try:
            if clock:
                await clock.pause()
        finally:
            await database.close()
