"""Read-only actionable run diagnostics, including legacy failure receipts."""

from __future__ import annotations

import json
import uuid
from copy import deepcopy
from pathlib import Path
from typing import Any

from sqlalchemy import select

from research_engine.config import Settings
from research_engine.db.models import (
    AgentExecution,
    AuditEvent,
    ResearchBudget,
    ResearchRun,
    UsageRecord,
)
from research_engine.db.session import Database
from research_engine.services.documents import DocumentStore
from research_engine.services.runtime import timing_summary


def execution_failure(
    execution: AgentExecution,
    artifact_dir: Path,
    original_validation: dict[str, Any] | None = None,
    context_limit: int | None = None,
) -> dict[str, Any] | None:
    failure = deepcopy(execution.provenance.get("failure"))
    original_validation = original_validation or execution.provenance.get("validation_failure")
    if (
        failure
        and failure.get("category") == "provider_error"
        and failure.get("error_type") == "ValueError"
        and original_validation
        and context_limit is not None
        and (ref := execution.provenance.get("request_artifact"))
    ):
        # Old receipts omitted the local ValueError message. Reconstruct only
        # the deterministic guard established by an intact dispatched-model
        # request and its frozen character cap; never guess from its category.
        try:
            request = json.loads(
                DocumentStore(artifact_dir).read(
                    execution.project_id, ref["location"], ref["content_hash"]
                )
            )
            actual = len(
                json.dumps(
                    {
                        k: v
                        for k, v in request["context"].items()
                        if k
                        not in {
                            "_system_prompt",
                            "_remaining_seconds",
                            "_semantic_repair_managed",
                            "_research_stage",
                        }
                    },
                    ensure_ascii=False,
                )
            )
        except (OSError, ValueError, KeyError, TypeError):
            actual = None
        if actual is not None and actual > context_limit:
            failure.update(
                category="application_context_limit",
                message="Agent context exceeds configured character limit; split the task",
                actual_chars=actual,
                maximum_chars=context_limit,
                diagnostic_reconstructed_from_request=True,
            )
    if (
        failure
        and failure.get("category")
        in {
            "budget_limit",
            "execution_limit",
            "application_context_limit",
        }
        and original_validation
        and any(
            attempt.get("validation_status") == "rejected"
            for attempt in execution.provenance.get("attempts", [])
        )
    ):
        # Historical receipts are immutable. Recover the primary cause for the
        # read-only diagnostic view from its durable attempt audit instead.
        failure = {
            **deepcopy(original_validation),
            "repair_blocker": failure,
            "terminal_error_type": failure.get("error_type", execution.error),
            "diagnostic_reconstructed_from_audit": True,
        }
    if failure:
        prefix = f"{execution.task_id}:" if execution.task_id else ""
        failure.setdefault(
            "stage", execution.operation_key.split(prefix, 1)[-1] if prefix else execution.agent
        )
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
        validation_audits = await session.scalars(
            select(AuditEvent)
            .where(AuditEvent.run_id == run_id, AuditEvent.event == "agent_attempt_failed")
            .order_by(AuditEvent.created_at, AuditEvent.id)
        )
        original_validation: dict[str, dict[str, Any]] = {}
        for audit in validation_audits:
            detail = audit.details.get("failure", {})
            identifier = audit.details.get("execution_id")
            if isinstance(identifier, str) and detail.get("category") in {
                "source_reference_validation",
                "search_plan_validation",
                "structured_output_validation",
            }:
                original_validation.setdefault(identifier, detail)
        failures = {
            execution.id: execution_failure(
                execution,
                artifact_dir or Settings().artifact_dir,
                original_validation.get(str(execution.id)),
                run.settings.get("models", {})
                .get(run.settings.get("agents", {}).get(execution.agent), {})
                .get("max_context_chars"),
            )
            for execution in executions
        }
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
                    else (failures[e.id] or {}).get("output_artifact"),
                    "provider": e.provider,
                    "model": e.model,
                    "duration_seconds": e.duration_seconds,
                    "provider_retry_count": e.retry_count,
                    "failure": failures[e.id],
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
            "can_resume": run.provenance.get("execution_protocol") == "canonical-v1"
            and run.status not in {"completed", "cancelled", "failed"},
            "execution_protocol": run.provenance.get("execution_protocol", "archived"),
            "restart_command": f"uv run research-engine run start {run.project_id} --profile {run.settings.get('execution_profile') or 'balanced'}",
            "restart_is_paid": True,
        }
