from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from sqlalchemy import select
from test_acquisition import seed_native

from research_engine.agents.acquisition import SearchPlan
from research_engine.config import load_configuration
from research_engine.db.models import (
    AccountingAdjustment,
    AgentExecution,
    AuditEvent,
    ResearchRun,
    UsageRecord,
)
from research_engine.providers.openai import ProviderFailure, strict_schema
from research_engine.services.accounting import (
    CostComponents,
    cumulative_model_dispatches,
    execution_components,
    interrupted_components,
)
from research_engine.services.budgets import BudgetExhausted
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
    artifact = Path("artifacts/d17312c7-b359-4d68-84b3-2a324bde786d/3d") / digest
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


async def test_bounded_dispatch_preserves_uncertainty_and_late_receipt_replaces_hold(
    database, project, profile, packed_request
):
    bound = bound_model_request(packed_request, profile)
    operation = await _operation(database, project, bound)
    async with database.transaction() as session:
        components, unbounded = await execution_components(session, operation)
        assert not unbounded
        assert components.token_estimated == Decimal("0.0029045")
        assert components.unreconciled == Decimal("0.236644")
        assert components.contingency == Decimal("0.059161")
        assert components.unknown_components == ["provider_usage_receipt_missing:missing-43"]
        session.add(
            AuditEvent(
                project_id=project.id,
                run_id=operation.run_id,
                task_id=operation.task_id,
                actor="engine",
                event="provider_usage_received",
                details={
                    "execution_id": str(operation.id),
                    "dispatch_attempt": "attempt-1",
                    "dispatch_id": "missing-43",
                    "kind": "model",
                    "receipt": {
                        "provider": "openai",
                        "usage_available": True,
                        "actual_cost": 0.001,
                        "request_id": "late-original",
                    },
                },
            )
        )
    async with database.transaction() as session:
        components, unbounded = await execution_components(session, operation)
        assert not unbounded and not components.unknown_components
        assert components.confirmed == Decimal("0.001")
        assert components.token_estimated == Decimal("0.0029045")
        assert components.unreconciled == components.contingency == 0


async def test_unbounded_dispatch_retains_existing_full_allocation_safeguard(database, project):
    operation = await _operation(database, project)
    async with database.transaction() as session:
        components, unbounded = await execution_components(session, operation)
        assert unbounded
        assert components.token_estimated == Decimal("0.0029045")
        config = load_configuration(Path("config"))
        held = interrupted_components(components, Decimal("4.860539"), config.accounting)
        assert held.exposure == Decimal("4.860539")


async def test_historical_bound_requires_matching_latest_approved_adjustment(
    database, project, profile, packed_request
):
    operation = await _operation(database, project)
    bound = bound_model_request(packed_request, profile)
    async with database.transaction() as session:
        usage = UsageRecord(
            project_id=project.id,
            run_id=operation.run_id,
            task_id=operation.task_id,
            operation_key="legacy-full-hold",
            provider="openai",
            cost=5,
            cost_kind="estimated",
            details={},
        )
        session.add(usage)
        await session.flush()
        components = CostComponents(
            unreconciled=Decimal("0.236644"),
            contingency=Decimal("0.059161"),
            breakdown=[
                {
                    "kind": "bounded_unreceipted_dispatch",
                    "amount": "0",
                    "execution_id": str(operation.id),
                    "dispatch_id": "wrong-id",
                    "exposure_bound": bound,
                }
            ],
        )
        adjustment = AccountingAdjustment(
            project_id=project.id,
            usage_id=usage.id,
            revision=1,
            evidence_key=f"test-{usage.id}",
            actor="human",
            reason="Approved conservative operation bound",
            method="human",
            before={},
            after=components.model_dump(mode="json"),
        )
        session.add(adjustment)
    async with database.transaction() as session:
        _, unbounded = await execution_components(session, operation)
        assert unbounded
        adjustment = await session.get(AccountingAdjustment, adjustment.id)
        after = dict(adjustment.after)
        after["breakdown"] = [{**after["breakdown"][0], "dispatch_id": "missing-43"}]
        # Synthetic test only: represent the correct approved immutable revision.
        session.add(
            AccountingAdjustment(
                project_id=project.id,
                usage_id=usage.id,
                revision=2,
                evidence_key=f"test-{usage.id}-2",
                actor="human",
                reason="Exact dispatch attribution",
                method="human",
                before=adjustment.after,
                after=after,
            )
        )
    async with database.transaction() as session:
        components, unbounded = await execution_components(session, operation)
        assert not unbounded
        assert components.unreconciled == Decimal("0.236644")
        assert components.unknown_components


async def test_model_call_count_includes_archived_receipts_but_not_financial_guards(
    database, project
):
    operation = await _operation(database, project)
    async with database.transaction() as session:
        planner = AgentExecution(
            project_id=project.id,
            run_id=operation.run_id,
            task_id=operation.task_id,
            agent="acquisition_planner",
            operation_key="legacy-planner",
            provider="openai",
            model="gpt-6-luna",
            status="completed",
            retry_count=1,
            provenance={
                "usage_receipts": [
                    {"provider": "openai", "request_id": "planner-retry", "usage_available": True}
                ]
            },
        )
        guard = AgentExecution(
            project_id=project.id,
            run_id=operation.run_id,
            task_id=operation.task_id,
            agent="verifier",
            operation_key="undispatched-budget-guard",
            provider="openai",
            model="gpt-6.1-terra",
            status="failed",
            retry_count=0,
            provenance={"dispatch_attempt": "before-dispatch", "failure": {"dispatched": False}},
        )
        session.add_all([planner, guard])
        await session.flush()
        for event_name, metadata in (
            (
                "agent_failed_usage",
                {
                    "usage_receipts": [
                        {
                            "provider": "openai",
                            "request_id": "planner-original",
                            "usage_available": True,
                        }
                    ]
                },
            ),
            (
                "provider_receipts",
                {
                    "receipts": [
                        {
                            "provider": "openai",
                            "request_id": "planner-original",
                            "usage_available": True,
                        }
                    ]
                },
            ),
        ):
            session.add(
                AuditEvent(
                    project_id=project.id,
                    run_id=operation.run_id,
                    task_id=operation.task_id,
                    actor="engine",
                    event=event_name,
                    details={"execution_id": str(planner.id), "usage": metadata},
                )
            )
        # Equal-cost search calls and local fetches do not consume model capacity.
        session.add(
            AuditEvent(
                project_id=project.id,
                run_id=operation.run_id,
                task_id=operation.task_id,
                actor="engine",
                event="provider_dispatch_started",
                details={"dispatch_id": "tavily", "kind": "search", "provider": "tavily"},
            )
        )
    async with database.transaction() as session:
        # Two SDK dispatches (including failed connection) plus two historical
        # planner calls. The just-created undispatched operation contributes zero.
        assert await cumulative_model_dispatches(session, operation.run_id, operation.task_id) == 4


async def test_real_sdk_dispatch_observer_preserves_missing_receipt_envelope(
    database, project, settings
):
    calls = []

    def recorded_connection_failure(request):
        calls.append(json.loads(request.content))
        raise httpx.RemoteProtocolError("Recorded offline connection failure", request=request)

    with patch.dict("os.environ", {"ARE_OFFLINE_MODEL_KEY": "offline-only"}):
        engine, _, run, task = await seed_native(database, project, settings)
        engine.config.acquisition.processing_version = 2
        engine.agents.transport = httpx.MockTransport(recorded_connection_failure)
        role = "acquisition_planner"
        effective = engine.config.models[engine.config.agents[role]]
        context = {
            "fixture": "Dense multilingual document: magyar és română",
            "_system_prompt": "Offline fixture",
        }
        packed = {
            "provider": effective.provider,
            "model": effective.model,
            "context": context,
            "system_prompt": context["_system_prompt"],
            "response_schema": strict_schema(SearchPlan),
            "input_metrics": {"schema_name": "SearchPlan"},
        }
        async with database.transaction() as session:
            current = await TaskRepository(session, project.id).get(task.id)
            current.provenance = {**current.provenance, "reservation": "4"}

        with pytest.raises(ProviderFailure):
            await engine.operation(
                project.id,
                run.id,
                task.id,
                "offline:connection-failure",
                role,
                SearchPlan,
                lambda: engine.agents.generate(role, context, SearchPlan),
                request=packed,
            )
    assert len(calls) == 1
    async with database.transaction() as session:
        operation = await session.scalar(
            select(AgentExecution).where(AgentExecution.run_id == run.id)
        )
        started = await session.scalar(
            select(AuditEvent).where(
                AuditEvent.run_id == run.id,
                AuditEvent.event == "provider_dispatch_started",
            )
        )
        bound = started.details["exposure_bound"]
        assert bound["missing_receipt"]
        assert (
            bound["request_artifact_content_hash"]
            == operation.provenance["request_artifact"]["content_hash"]
        )
        assert bound["maximum_output_tokens"] == calls[0]["max_completion_tokens"]
        components, unbounded = await execution_components(session, operation)
        assert not unbounded and components.unreconciled > 0
        assert components.confirmed == components.token_estimated == 0
        assert components.unknown_components
        assert await cumulative_model_dispatches(session, run.id, task.id) == 1
    # The real financial preflight can schedule unrelated work while the bounded
    # uncertainty remains held. No second provider request is made by preflight.
    await engine._operation_preflight(project.id, run.id, task.id, role, SearchPlan, request=packed)
    assert len(calls) == 1
    # Synthetic corruption removes the bound to exercise the unchanged fail-closed
    # path; this is isolated test data, never production history.
    async with database.transaction() as session:
        event = await session.get(AuditEvent, started.id)
        event.details = {k: v for k, v in event.details.items() if k != "exposure_bound"}
    with pytest.raises(BudgetExhausted, match="Unreconciled provider dispatch"):
        await engine._operation_preflight(
            project.id, run.id, task.id, role, SearchPlan, request=packed
        )
    assert len(calls) == 1
