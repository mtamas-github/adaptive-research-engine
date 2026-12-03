"""Actual rejected M2 output retains its cause when no correction can dispatch."""

from __future__ import annotations

import copy
import json
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select
from test_canonical_operations import seed

from research_engine.agents.answers import FactualSynthesisBatch
from research_engine.db.models import AgentExecution, Artifact, AuditEvent
from research_engine.providers.diagnostics import ExecutionDeadlineError
from research_engine.services.accounting import execution_components
from research_engine.services.answers import validate_synthesis_batch
from research_engine.services.budgets import BudgetExhausted
from research_engine.services.run_diagnostics import run_diagnostics

FIXTURE = Path(__file__).parent / "fixtures" / "m2-synthesis-rejection"
ORIGINAL_ERROR = "Every synthesis premise needs its own source reference"


@pytest.mark.parametrize("guard_type", [BudgetExhausted, ExecutionDeadlineError])
async def test_actual_output_rejection_is_primary_when_repair_cannot_dispatch(
    database, project, settings, monkeypatch, guard_type
):
    raw = (FIXTURE / "original-response.json").read_text()
    context = json.loads((FIXTURE / "original-request.json").read_text())["context"]
    context.pop("_report_operation_key", None)  # Separate report funding is tested elsewhere.
    calls = []

    def recorded(request):
        calls.append(request)
        return httpx.Response(
            200,
            request=request,
            json={
                "id": "offline-actual-rejected-M2-response",
                "object": "chat.completion",
                "created": 1,
                "model": "gpt-6.1-terra",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": raw},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 14700,
                    "completion_tokens": 7240,
                    "completion_tokens_details": {"reasoning_tokens": 202},
                },
            },
        )

    engine, run, task = await seed(database, project, settings, monkeypatch, recorded, retries=0)
    engine.config.agents["acquisition_writer"] = "terra_medium"
    profile = engine.config.models["terra_medium"]
    profile.api_key_env = "CANONICAL_TEST_KEY"
    profile.max_output_tokens, profile.timeout = 8192, 2
    ordinary = engine._operation_preflight

    async def guarded(*args, **kwargs):
        await ordinary(*args, **kwargs)
        if calls:
            raise guard_type("Recorded resource ceiling prevents another correction")

    monkeypatch.setattr(engine, "_operation_preflight", guarded)
    with pytest.raises(guard_type) as caught:
        await engine.agent(
            project.id,
            run.id,
            task.id,
            "recorded:actual-M2-rejection",
            "acquisition_writer",
            FactualSynthesisBatch,
            context,
            lossless=True,
            validate=lambda value: validate_synthesis_batch(value, context),
        )
    assert len(calls) == 1
    assert ORIGINAL_ERROR in str(caught.value)
    assert "Recorded resource ceiling" in str(caught.value)
    async with database.transaction() as session:
        execution = await session.scalar(
            select(AgentExecution).where(AgentExecution.run_id == run.id)
        )
        assert execution.status == "failed" and execution.error == guard_type.__name__
        failure = execution.provenance["failure"]
        assert failure["category"] == "source_reference_validation"
        assert failure["message"] == ORIGINAL_ERROR
        assert failure["terminal_error_type"] == guard_type.__name__
        assert failure["repair_blocker"]["error_type"] == guard_type.__name__
        assert failure["exception_chain"] == [
            "OperationValidationError",
            "ValueError",
            guard_type.__name__,
        ]
        assert execution.provenance["usage_complete"] is True
        assert len(execution.provenance["usage_receipts"]) == 1
        assert len(execution.provenance["attempts"]) == 1
        assert execution.provenance["retry_policy"]["repair_used"] == 1
        assert execution.provenance["response_artifacts"]
        assert execution.provenance["rejected_outputs"] == [failure["output_artifact"]]
        original_ref = execution.provenance["original_request_artifact"]
        latest_ref = execution.provenance["request_artifact"]
        original_request = json.loads(
            engine.artifacts.read(
                project.id, original_ref["location"], original_ref["content_hash"]
            )
        )
        latest_request = json.loads(
            engine.artifacts.read(project.id, latest_ref["location"], latest_ref["content_hash"])
        )
        assert "correction" not in original_request["context"]
        assert ORIGINAL_ERROR in latest_request["context"]["correction"]["reason"]
        rejected = await session.scalar(
            select(Artifact).where(
                Artifact.run_id == run.id, Artifact.kind == "acquisition_rejected_output"
            )
        )
        assert json.loads(
            engine.artifacts.read(project.id, rejected.location, rejected.content_hash)
        ) == json.loads(raw)
        components, unknown = await execution_components(session, execution)
        assert not unknown and components.token_estimated == Decimal("0.050900")
        execution_id = execution.id
        # Reproduce the old historical receipt without rewriting its audit trail.
        stored = copy.deepcopy(execution.provenance)
        stored["failure"] = stored["failure"]["repair_blocker"]
        execution.provenance = stored
    before = copy.deepcopy(stored)
    diagnostics = await run_diagnostics(database, run.id)
    projected = next(item for item in diagnostics["executions"] if item["id"] == str(execution_id))
    assert projected["failure"]["message"] == ORIGINAL_ERROR
    assert projected["failure"]["diagnostic_reconstructed_from_audit"]
    assert projected["failure"]["repair_blocker"]["error_type"] == guard_type.__name__
    assert projected["output_artifact"]
    async with database.transaction() as session:
        execution = await session.get(AgentExecution, execution_id)
        assert execution.provenance == before  # Diagnostic projection is read-only.
        starts = list(
            await session.scalars(
                select(AuditEvent).where(
                    AuditEvent.run_id == run.id, AuditEvent.event == "provider_dispatch_started"
                )
            )
        )
        assert len(starts) == 1
