"""Read-only actionable run diagnostics, including legacy failure receipts."""

from __future__ import annotations

import json
import uuid
from copy import deepcopy
from pathlib import Path
from typing import Any

from sqlalchemy import select

from research_engine.acquisition_config import AcquisitionScope
from research_engine.agents.acquisition import SearchPlan
from research_engine.config import Settings
from research_engine.db.models import (
    AgentExecution,
    AuditEvent,
    ResearchBudget,
    ResearchRun,
    UsageRecord,
)
from research_engine.db.session import Database
from research_engine.providers.diagnostics import SemanticValidationError
from research_engine.services.documents import DocumentStore
from research_engine.services.runtime import timing_summary
from research_engine.services.search_plan import validate_search_plan


def execution_failure(execution: AgentExecution, artifact_dir: Path) -> dict[str, Any] | None:
    """Enrich legacy errors by verified offline replay; never rewrite their receipts."""
    failure: dict[str, Any] | None = deepcopy(execution.provenance.get("failure"))
    if not failure:
        return None
    prefix = f"{execution.task_id}:" if execution.task_id else ""
    failure.setdefault(
        "stage", execution.operation_key.split(prefix, 1)[-1] if prefix else execution.agent
    )
    if execution.error != "OperationValidationError" or failure.get("validation"):
        return failure
    request_ref = execution.provenance.get("request_artifact")
    rejected_ref = failure.get("output_artifact")
    if not request_ref or not rejected_ref:
        return failure
    try:
        store = DocumentStore(artifact_dir)
        request = json.loads(
            store.read(execution.project_id, request_ref["location"], request_ref["content_hash"])
        )
        if request.get("response_schema", {}).get("title") != "SearchPlan":
            return failure
        plan = SearchPlan.model_validate_json(
            store.read(execution.project_id, rejected_ref["location"], rejected_ref["content_hash"])
        )
        context = request["context"]
        try:
            validate_search_plan(
                plan, AcquisitionScope.model_validate(context["scope"]), context["requirements"]
            )
        except SemanticValidationError as error:
            failure.update(
                recorded_category=failure.get("category"),
                category="search_plan_validation",
                message=str(error),
                validation=error.validation_details,
                diagnostic_enrichment="hash-verified preserved artifact replay; persisted failure unchanged",
            )
    except (OSError, ValueError, KeyError) as error:
        failure["diagnostic_replay_error"] = type(error).__name__
    return failure


async def run_diagnostics(
    database: Database, run_id: uuid.UUID, *, artifact_dir: Path | None = None
) -> dict[str, Any]:
    async with database.transaction() as session:
        run = await session.get(ResearchRun, run_id)
        if run is None:
            raise ValueError("Unknown research run")
        executions = list(
            await session.scalars(
                select(AgentExecution)
                .where(AgentExecution.run_id == run_id)
                .order_by(AgentExecution.created_at)
            )
        )
        audits = list(
            await session.scalars(
                select(AuditEvent).where(
                    AuditEvent.run_id == run_id, AuditEvent.event == "model_fallback"
                )
            )
        )
        usage = list(await session.scalars(select(UsageRecord).where(UsageRecord.run_id == run_id)))
        budgets = list(
            await session.scalars(
                select(ResearchBudget).where(
                    ResearchBudget.project_id == run.project_id,
                    ResearchBudget.scope_id.in_([run.project_id, run_id]),
                )
            )
        )
        failure = run.provenance.get("failure")
        if failure is None and run.stop_reason == "planning_failed":
            causes = [a.details.get("error_type") for a in audits]
            terminal = (
                causes[-1]
                if causes
                else next((e.error for e in reversed(executions) if e.error), "unknown")
            )
            failure = {
                "message": f"Initial strategic planning failed; terminal recorded cause: {terminal}. Legacy retry code did not retain the first-attempt exception. Use a new run after reviewing the current Director profile; timed-out requests may have been billed.",
                "legacy_terminal_error_type": terminal,
                "first_attempt_error_known": False,
                "restart_required": True,
            }
        profile_name = run.settings.get("agents", {}).get("director")
        profile = run.settings.get("models", {}).get(profile_name, {})
        return {
            "run_id": str(run.id),
            "project_id": str(run.project_id),
            "status": run.status,
            "stop_reason": run.stop_reason,
            "wave": run.wave,
            **timing_summary(run),
            "duration_seconds": (run.ended_at - run.started_at).total_seconds()
            if run.ended_at
            else None,
            "recorded_director": {
                "profile": profile_name,
                **{
                    k: profile.get(k)
                    for k in (
                        "model",
                        "reasoning_effort",
                        "timeout",
                        "retries",
                        "max_output_tokens",
                        "max_context_chars",
                    )
                },
            },
            "failure": failure,
            "executions": [
                {
                    "id": str(e.id),
                    "operation_key": e.operation_key,
                    "error": e.error,
                    "task_id": str(e.task_id) if e.task_id else None,
                    "status": e.status,
                    "output_artifact": e.output
                    if e.agent == "researcher"
                    else (e.provenance.get("failure") or {}).get("output_artifact"),
                    "provider": e.provider,
                    "model": e.model,
                    "duration_seconds": e.duration_seconds,
                    "provider_retry_count": e.retry_count,
                    "failure": execution_failure(e, artifact_dir or Settings().artifact_dir),
                    "request_artifact": e.provenance.get("request_artifact"),
                    "input_metrics": e.provenance.get("input_metrics"),
                }
                for e in executions
            ],
            "usage": [
                {
                    "operation_key": u.operation_key,
                    "cost_usd": str(u.cost),
                    "cost_kind": u.cost_kind,
                    "billing_unknown": u.details.get(
                        "billing_unknown",
                        u.details.get("conservative_allocation_charge", False)
                        or not all(
                            e.status == "completed" and e.provenance.get("usage_complete")
                            for e in executions
                            if e.task_id == u.task_id
                        )
                        or not any(e.task_id == u.task_id for e in executions),
                    ),
                    "details": u.details,
                }
                for u in usage
            ],
            "budgets": [
                {
                    "scope": b.scope,
                    "limit_usd": str(b.limit),
                    "spent_usd": str(b.spent),
                    "reserved_usd": str(b.reserved),
                    "available_usd": str(b.limit - b.spent - b.reserved),
                }
                for b in budgets
            ],
            "can_resume": run.status not in {"completed", "cancelled", "failed"},
            "restart_command": f"uv run research-engine run start {run.project_id} --profile {run.settings.get('execution_profile') or 'balanced'}",
            "restart_is_paid": True,
        }
