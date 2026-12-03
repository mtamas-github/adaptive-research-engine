from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from pathlib import Path

import pytest

from research_engine.config import load_configuration
from research_engine.db.models import (
    AgentExecution,
    AuditEvent,
    ResearchRun,
)
from research_engine.services.operation_exposure import (
    bound_model_request,
    validated_exposure_bound,
)
from research_engine.services.tasks import TaskRepository


@pytest.fixture
def profile():
    return (
        load_configuration(Path("config"), "comprehensive")
        .models["luna_low"]
        .model_copy(update={"max_output_tokens": 8192})
    )


@pytest.fixture
def packed_request():
    return {
        "provider": "openai",
        "model": "gpt-6-luna",
        "profile": "luna_low_processing_v2",
        "context": {"passages": ["Magyar és română: árvíztűrő"], "_semantic_repair_managed": True},
        "system_prompt": "Extract evidence.",
        "response_schema": {"type": "object", "properties": {}},
        "input_metrics": {"schema_name": "ExtractionChoices"},
    }


def test_missing_receipt_bound_uses_provider_cap_and_worst_standard_pricing(
    profile, packed_request
):
    bound = bound_model_request(packed_request, profile)
    assert bound is not None
    assert bound["maximum_input_tokens"] == 922_000
    assert bound["maximum_output_tokens"] == 8192
    assert Decimal(bound["input_rate_per_million"]) == Decimal("0.25")
    assert Decimal(bound["output_rate_per_million"]) == Decimal("0.75")
    assert Decimal(bound["unreconciled_upper_bound"]) == Decimal("0.236644")
    assert Decimal(bound["contingency"]) == Decimal("0.059161")
    assert bound["missing_receipt"]
    body = json.dumps({"passages": packed_request["context"]["passages"]}, ensure_ascii=False)
    assert bound["request_metrics"]["body_utf8_bytes"] == len(body.encode("utf-8"))
    # Reasoning is within max_completion_tokens, retries are separate dispatches,
    # and cached reads do not reduce this conservative missing-receipt estimate.
    other = profile.model_copy(update={"cached_input_per_million": 0.00001, "retries": 5})
    assert bound_model_request(packed_request, other) == bound


def test_actual_recorded_request_has_integrity_checked_bound(profile):
    digest = "3db6482db25fc7db2ba8232e64b7547fee4e70c3de00b645bb91d0e3117617e7"
    artifact = Path(__file__).parent / "fixtures/acquisition/recorded-bounded-request.json"
    if not artifact.exists():
        pytest.skip("Recorded production packed_request not present in this checkout")
    data = artifact.read_bytes()
    assert hashlib.sha256(data).hexdigest() == digest
    bound = bound_model_request(json.loads(data), profile, request_artifact_content_hash=digest)
    assert bound is not None
    assert bound["request_metrics"]["body_utf8_bytes"] == 37129
    assert bound["request_metrics"]["system_prompt_utf8_bytes"] == 6386
    assert bound["request_metrics"]["schema_utf8_bytes"] == 2656
    assert bound["request_artifact_content_hash"] == digest
    assert Decimal(bound["unreconciled_upper_bound"]) + Decimal(bound["contingency"]) == Decimal(
        "0.295805"
    )


def test_bound_fails_closed_for_unknown_caps_tampering_and_incompatible_request(
    profile, packed_request
):
    bound = bound_model_request(packed_request, profile)
    assert bound is not None
    assert (
        bound_model_request(
            packed_request, profile, provider_documentation="unreviewed changed rates"
        )
        is None
    )
    assert bound_model_request({**packed_request, "model": "another-model"}, profile) is None
    assert (
        bound_model_request({**packed_request, "tools": [{"type": "web_search"}]}, profile) is None
    )
    assert (
        bound_model_request(
            packed_request, profile.model_copy(update={"max_output_tokens": 128001})
        )
        is None
    )
    for changes in (
        {"missing_receipt": False},
        {"unreconciled_upper_bound": "0"},
        {"input_rate_per_million": "0.01"},
        {"contingency": "0"},
        {"documentation_sha256": "0" * 64},
        {"model": "gpt-6.2-sol"},
    ):
        assert (
            validated_exposure_bound({**bound, **changes}, provider="openai", model="gpt-6-luna")
            is None
        )


async def _operation(database, project, bound=None):
    async with database.transaction() as session:
        task, _ = await TaskRepository(session, project.id).add("Synthetic unreceipted dispatch")
        run = ResearchRun(project_id=project.id, config_hash="test", settings={})
        session.add(run)
        await session.flush()
        operation = AgentExecution(
            project_id=project.id,
            run_id=run.id,
            task_id=task.id,
            agent="acquisition_extractor",
            operation_key="extract:missing-receipt",
            provider="openai",
            model="gpt-6-luna",
            status="completed",
            provenance={"dispatch_attempt": "attempt-1"},
        )
        session.add(operation)
        await session.flush()
        for dispatch_id, extra in (
            ("missing-43", {"exposure_bound": bound} if bound else {}),
            ("retry-44", {}),
        ):
            session.add(
                AuditEvent(
                    project_id=project.id,
                    run_id=run.id,
                    task_id=task.id,
                    actor="engine",
                    event="provider_dispatch_started",
                    details={
                        "execution_id": str(operation.id),
                        "dispatch_attempt": "attempt-1",
                        "dispatch_id": dispatch_id,
                        "provider": "openai",
                        "model": "gpt-6-luna",
                        "kind": "model",
                        **extra,
                    },
                )
            )
        session.add(
            AuditEvent(
                project_id=project.id,
                run_id=run.id,
                task_id=task.id,
                actor="engine",
                event="provider_usage_received",
                details={
                    "execution_id": str(operation.id),
                    "dispatch_attempt": "attempt-1",
                    "dispatch_id": "retry-44",
                    "kind": "model",
                    "receipt": {
                        "provider": "openai",
                        "usage_available": True,
                        "estimated_cost": 0.0029045,
                        "actual_cost": None,
                        "request_id": "retry-success",
                    },
                },
            )
        )
    return operation
