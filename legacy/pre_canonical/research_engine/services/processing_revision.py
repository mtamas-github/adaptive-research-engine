"""Approved, narrowly scoped processing compatibility; original acquisition stays frozen."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select

from research_engine.acquisition_resources_config import ResearchStagePolicy
from research_engine.config import Configuration
from research_engine.db.models import AgentExecution, AuditEvent, ResearchRun, ResearchTask
from research_engine.db.session import Database


def compatible_processing(original: Configuration, updated: Configuration) -> bool:
    a, b = original.model_dump(mode="json"), updated.model_dump(mode="json")
    old_name, new_name = (
        original.agents["acquisition_extractor"],
        updated.agents["acquisition_extractor"],
    )
    if old_name != new_name:
        if new_name in original.models:
            return False
        b["models"][old_name] = b["models"].pop(new_name)
        b["agents"]["acquisition_extractor"] = old_name
        b["acquisition"]["extractor_profile"] = a["acquisition"]["extractor_profile"]
    for value in (a, b):
        for key in (
            "processing_version",
            "semantic_correction_attempts",
            "downstream_reserve_usd",
            "batch_chars",
            "max_model_calls",
            "question_driven",
        ):
            value["acquisition"].pop(key, None)
        value["research"].pop("timeout", None)
        value["limits"].pop("max_seconds", None)
        # Only the existing extractor's completion allowance may differ.
        value["models"][original.agents["acquisition_extractor"]].pop("max_output_tokens", None)
    return a == b


def proposed_processing(config: Configuration, *, output_tokens: int = 4096) -> Configuration:
    updated = config.model_copy(deep=True)
    updated.acquisition.processing_version = 2
    updated.acquisition.semantic_correction_attempts = 2
    updated.acquisition.batch_chars = 28000
    updated.acquisition.max_model_calls = 240
    updated.research.timeout = 10800
    updated.limits.max_seconds = 14400
    if output_tokens != config.models[config.agents["acquisition_extractor"]].max_output_tokens:
        profile_name = config.agents["acquisition_extractor"] + "_processing_v2"
        updated.models[profile_name] = config.models[
            config.agents["acquisition_extractor"]
        ].model_copy(update={"max_output_tokens": output_tokens})
        updated.agents["acquisition_extractor"] = profile_name
        updated.acquisition.extractor_profile = profile_name
    if not compatible_processing(config, updated):
        raise ValueError("Processing revision changes frozen research or source policy")
    return updated


async def revise_processing(
    database: Database,
    run_id: uuid.UUID,
    task_id: uuid.UUID,
    *,
    apply: bool = False,
    output_tokens: int = 4096,
) -> dict[str, Any]:
    async with database.transaction() as session:
        run = await session.get(ResearchRun, run_id)
        task = await session.get(ResearchTask, task_id)
        if (
            not run
            or not task
            or run.project_id != task.project_id
            or task.provenance.get("run_id") != str(run_id)
        ):
            raise ValueError("The existing investigation identity must match")
        if run.active_started_at or run.status not in {"review", "paused", "completed"}:
            raise ValueError("Processing revision requires an idle run")
        if await session.scalar(
            select(AgentExecution.id).where(
                AgentExecution.run_id == run_id, AgentExecution.status == "started"
            )
        ):
            raise ValueError("An uncertain operation must be reconciled first")
        existing = run.provenance.get("processing_revision")
        if existing:
            return {"applied": False, "duplicate": True, "revision": existing}
        original = Configuration.model_validate(run.settings)
        updated = proposed_processing(original, output_tokens=output_tokens)
        revision = {
            "version": 2,
            "original_config_hash": run.config_hash,
            "original_settings": run.settings,
            "processing_config_hash": updated.fingerprint(),
            "task_id": str(task_id),
            "reason": "User-approved consolidated production reliability correction; unfinished processing only",
            "preserved_wave": run.wave,
            "preserved_attempt": task.attempt_count,
            "preserved_active_seconds": run.active_seconds,
            "output_allowance_basis": "Existing validated allowance; output-aware splitting"
            if output_tokens == 4096
            else "Unpaid provider capability verification attached",
        }
        if apply:
            run.settings = updated.model_dump(mode="json")
            run.config_hash = updated.fingerprint()
            run.provenance = {**run.provenance, "processing_revision": revision}
            session.add(
                AuditEvent(
                    project_id=run.project_id,
                    run_id=run_id,
                    task_id=task_id,
                    actor="human",
                    event="processing_compatibility_revision",
                    details=revision,
                )
            )
        return {"applied": apply, "revision": revision, "paid_calls": 0}


async def revise_question_orchestration(
    database: Database,
    run_id: uuid.UUID,
    task_id: uuid.UUID,
    *,
    apply: bool = False,
    policy: ResearchStagePolicy | None = None,
    gap_leads: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Opt unfinished processing into the approved sequence, preserving frozen acquisition."""
    async with database.transaction() as session:
        run = await session.get(ResearchRun, run_id, with_for_update=apply)
        task = await session.get(ResearchTask, task_id, with_for_update=apply)
        if (
            not run
            or not task
            or run.project_id != task.project_id
            or task.provenance.get("run_id") != str(run_id)
        ):
            raise ValueError("The existing investigation identity must match")
        if run.active_started_at or run.status not in {"review", "paused", "completed"}:
            raise ValueError("Orchestration revision requires an idle existing run")
        if await session.scalar(
            select(AgentExecution.id).where(
                AgentExecution.run_id == run_id, AgentExecution.status == "started"
            )
        ):
            raise ValueError("Reconcile uncertain operations before an orchestration revision")
        current = Configuration.model_validate(run.settings)
        if current.acquisition.processing_version != 2:
            raise ValueError(
                "Question-driven recovery requires the existing versioned evidence processing"
            )
        existing = run.provenance.get("question_orchestration")
        if existing:
            return {"applied": False, "duplicate": True, "revision": existing, "paid_calls": 0}
        selected = policy or ResearchStagePolicy(enabled=True)
        if not selected.enabled:
            raise ValueError("Explicitly enable the reviewed question-driven policy")
        updated = current.model_copy(deep=True)
        updated.acquisition.question_driven = selected
        if not compatible_processing(current, updated):
            raise ValueError("Orchestration revision changed frozen research or permissions")
        revision = {
            "version": 1,
            "baseline_id": selected.baseline_id,
            "previous_config_hash": run.config_hash,
            "previous_settings": run.settings,
            "config_hash": updated.fingerprint(),
            "task_id": str(task_id),
            "reason": "User-approved question-driven orchestration; no financial ceiling, evidence standard or business objective changes",
            "policy": selected.model_dump(mode="json"),
            "gap_leads": gap_leads or [],
            "gap_lead_status": "Provisional navigation; not verified findings or an evidence-policy waiver",
            "preserved_wave": run.wave,
            "preserved_attempt": task.attempt_count,
            "preserved_active_seconds": run.active_seconds,
        }
        if apply:
            processing = dict(run.provenance.get("processing_revision") or {})
            if processing:
                processing["processing_config_hash"] = updated.fingerprint()
            else:
                processing = {
                    "version": 2,
                    "original_config_hash": run.config_hash,
                    "original_settings": run.settings,
                    "processing_config_hash": updated.fingerprint(),
                    "task_id": str(task_id),
                    "reason": revision["reason"],
                }
            run.settings = updated.model_dump(mode="json")
            run.config_hash = updated.fingerprint()
            run.provenance = {
                **run.provenance,
                "processing_revision": processing,
                "question_orchestration": revision,
            }
            session.add(
                AuditEvent(
                    project_id=run.project_id,
                    run_id=run_id,
                    task_id=task_id,
                    actor="human",
                    event="question_orchestration_revision",
                    details=revision,
                )
            )
        return {"applied": apply, "revision": revision, "paid_calls": 0}
