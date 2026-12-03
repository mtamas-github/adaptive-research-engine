from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select

from research_engine.acquisition_resources_config import ResearchStagePolicy, StageLimit
from research_engine.agents.acquisition import SearchPlan
from research_engine.config import load_configuration
from research_engine.db.models import AuditEvent, ResearchRun
from research_engine.providers.dispatch import observer
from research_engine.providers.openai import StructuredProvider, strict_schema
from research_engine.services.acquisition_resources import ResearchStageBudget, StageBudgetExhausted
from research_engine.services.operation_exposure import bound_model_request
from research_engine.services.tasks import TaskRepository


@pytest.fixture
def model():
    return (
        load_configuration(Path("config"))
        .models["luna_low"]
        .model_copy(update={"max_output_tokens": 8192})
    )


@pytest.fixture
def packed(model):
    return {
        "provider": model.provider,
        "model": model.model,
        "context": {"text": "magyar, română; dense original evidence"},
        "system_prompt": "Assess retained evidence.",
        "response_schema": strict_schema(SearchPlan),
        "input_metrics": {"schema_name": "SearchPlan"},
    }


@pytest.fixture
async def scope(database, project):
    async with database.transaction() as session:
        task, _ = await TaskRepository(session, project.id).add(
            "Synthetic stage-resource investigation"
        )
        run = ResearchRun(project_id=project.id, config_hash="stage-resource-test", settings={})
        session.add(run)
        await session.flush()
    return {"project_id": project.id, "run_id": run.id, "task_id": task.id}


def policy(**limits):
    return ResearchStagePolicy(
        enabled=True, stages={k: StageLimit(**v) for k, v in limits.items()}, protected_stages=[]
    )


def test_default_stage_caps_and_explicit_scope_do_not_create_spending_targets():
    p = ResearchStagePolicy(enabled=True)
    guard = ResearchStageBudget(p)
    assert sum(v.max_cost_usd for v in p.stages.values()) == Decimal(".974")
    assert guard.stage_for("critic", "task:acquisition:qd:criticism:key:repair:2") == "criticism"
    assert (
        guard.stage_for("verifier", "unrelated", {"_research_stage": "verification"})
        == "verification"
    )
    assert guard.stage_for("critic", "historical:factual:chunk") is None
    with pytest.raises(StageBudgetExhausted, match="Unknown"):
        guard.stage_for("critic", "qd:unknown:key")


def test_stage_policy_fingerprint_content_survives_postgres_jsonb_key_order():
    initial = ResearchStagePolicy(enabled=True)
    persisted = json.loads(json.dumps(initial.model_dump(mode="json"), sort_keys=True))
    restored = ResearchStagePolicy.model_validate(persisted)
    assert initial.model_dump_json() == restored.model_dump_json()


async def record_model(
    database,
    scope,
    guard,
    packed,
    model,
    dispatch,
    stage="extraction",
    cost=".01",
    available="1.037446",
):
    async with database.transaction() as session:
        resource = await guard.before_model(
            session,
            **scope,
            stage=stage,
            role="acquisition_extractor",
            key=f"qd:{stage}:{dispatch}",
            request=packed,
            profile=model,
            available_usd=Decimal(available),
        )
        session.add(
            AuditEvent(
                **scope,
                actor="engine",
                event="provider_dispatch_started",
                details={
                    "dispatch_id": dispatch,
                    "kind": "model",
                    "provider": model.provider,
                    "model": model.model,
                    "research_resources": resource,
                },
            )
        )
        session.add(
            AuditEvent(
                **scope,
                actor="engine",
                event="provider_usage_received",
                details={
                    "dispatch_id": dispatch,
                    "kind": "model",
                    "receipt": {
                        "provider": model.provider,
                        "usage_available": True,
                        "actual_cost": float(cost),
                        "estimated_cost": 0.001,
                    },
                },
            )
        )
    return resource


async def test_stage_counts_actual_dispatches_including_semantic_repair_across_recovery(
    database, scope, model, packed
):
    p = policy(extraction={"max_model_calls": 2, "max_cost_usd": ".08"})
    guard = ResearchStageBudget(p)
    await record_model(database, scope, guard, packed, model, "first")
    # A new controller and a semantic-repair suffix reuse durable stage totals.
    guard = ResearchStageBudget(p)
    resource = await record_model(database, scope, guard, packed, model, "first:repair:1")
    assert resource["model_calls_before"] == 1 and Decimal(resource["cost_before"]) == Decimal(
        ".01"
    )
    async with database.transaction() as session:
        with pytest.raises(StageBudgetExhausted, match="model-call ceiling"):
            await guard.before_model(
                session,
                **scope,
                stage="extraction",
                role="acquisition_extractor",
                key="qd:extraction:new",
                request=packed,
                profile=model,
                available_usd=1,
            )
        snap = await guard.snapshot(session, **scope)
        assert snap["stages"]["extraction"]["model_calls"] == 2
        assert snap["total_cost"] == Decimal(".02")


async def test_receipts_not_task_outcomes_enforce_cumulative_cost(database, scope, model, packed):
    guard = ResearchStageBudget(policy(extraction={"max_model_calls": 6, "max_cost_usd": ".08"}))
    await record_model(database, scope, guard, packed, model, "rejected-output", cost=".079")
    async with database.transaction() as session:
        with pytest.raises(StageBudgetExhausted, match="cost ceiling"):
            await guard.before_model(
                session,
                **scope,
                stage="extraction",
                role="acquisition_extractor",
                key="qd:extraction:repair:1",
                request=packed,
                profile=model,
                available_usd=1,
            )


async def test_protected_completion_capacity_and_optional_expensive_critic(
    database, scope, model, packed
):
    guard = ResearchStageBudget(ResearchStagePolicy(enabled=True))
    async with database.transaction() as session:
        with pytest.raises(StageBudgetExhausted, match="completion capacity"):
            await guard.before_model(
                session,
                **scope,
                stage="extraction",
                role="acquisition_extractor",
                key="qd:extraction:1",
                request=packed,
                profile=model,
                available_usd=Decimal(".60"),
            )
        result = await guard.before_model(
            session,
            **scope,
            stage="coverage",
            role="acquisition_coverage",
            key="qd:coverage:1",
            request=packed,
            profile=model,
            available_usd=Decimal(".41"),
        )
        assert Decimal(result["protected_completion_reserve"]) == Decimal(".40")
        result = await guard.before_model(
            session,
            **scope,
            stage="report",
            role="acquisition_writer",
            key="qd:report:1",
            request=packed,
            profile=model,
            available_usd=Decimal(".01"),
        )
        assert Decimal(result["protected_completion_reserve"]) == 0
        opus = model.model_copy(
            update={
                "provider": "openrouter",
                "model": "anthropic/claude-opus-5.5",
                "max_output_tokens": 16384,
                "input_per_million": 4.0,
                "output_per_million": 20.0,
            }
        )
        with pytest.raises(StageBudgetExhausted, match="cost ceiling"):
            await guard.before_model(
                session,
                **scope,
                stage="criticism",
                role="critic",
                key="qd:criticism:optional",
                request=packed,
                profile=opus,
                available_usd=Decimal("1.037446"),
            )


async def test_search_retry_attempts_have_durable_aggregate_cap(database, scope):
    guard = ResearchStageBudget(ResearchStagePolicy(enabled=True))
    for n in range(4):
        async with database.transaction() as session:
            resource = await guard.before_search(
                session,
                **scope,
                stage="acquisition",
                key=f"qd:acquisition:search:{n}",
                parameters={"search_depth": "advanced"},
                usd_per_credit=Decimal(".008"),
                available_usd=1,
            )
            session.add(
                AuditEvent(
                    **scope,
                    actor="engine",
                    event="provider_dispatch_started",
                    details={
                        "dispatch_id": f"search-{n}",
                        "kind": "search",
                        "provider": "tavily",
                        "research_resources": resource,
                    },
                )
            )
            # One dispatched search has no receipt: its exact maximum credit
            # exposure remains held, never presumed to be a free failure.
            if n:
                session.add(
                    AuditEvent(
                        **scope,
                        actor="engine",
                        event="provider_usage_received",
                        details={
                            "dispatch_id": f"search-{n}",
                            "kind": "search",
                            "receipt": {
                                "provider": "tavily",
                                "credits": 2,
                                "usd_per_credit": ".008",
                            },
                        },
                    )
                )
    async with database.transaction() as session:
        snap = await guard.snapshot(session, **scope)
        assert snap["stages"]["acquisition"]["cost"] == Decimal(".064")
        assert snap["stages"]["acquisition"]["unreconciled_dispatches"] == ["search-0"]
        with pytest.raises(StageBudgetExhausted, match="search-call ceiling"):
            await guard.before_search(
                session,
                **scope,
                stage="acquisition",
                key="qd:acquisition:search:retry",
                parameters={"search_depth": "advanced"},
                usd_per_credit=0.008,
                available_usd=1,
            )


async def test_actual_sdk_nested_retry_guard_preserves_prior_receipt_without_second_dispatch(
    database, scope, monkeypatch, model, packed
):
    config = load_configuration(Path("config"))
    name = config.agents["acquisition_planner"]
    config.models[name] = model.model_copy(
        update={"api_key_env": "STAGE_OFFLINE_KEY", "retries": 1}
    )
    monkeypatch.setenv("STAGE_OFFLINE_KEY", "offline-only")
    guard = ResearchStageBudget(policy(coverage={"max_model_calls": 1, "max_cost_usd": ".20"}))
    calls = []

    def malformed(request):
        calls.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "id": "recorded",
                "object": "chat.completion",
                "created": 0,
                "model": model.model,
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "{}"},
                    }
                ],
                "usage": {"prompt_tokens": 100, "completion_tokens": 10},
            },
            headers={"x-request-id": "recorded-first"},
        )

    async def persist(event, details):
        async with database.transaction() as session:
            if event == "provider_dispatch_started":
                resource = await guard.before_model(
                    session,
                    **scope,
                    stage="coverage",
                    role="acquisition_planner",
                    key="qd:coverage:1",
                    request=packed,
                    profile=config.models[name],
                    available_usd=1,
                )
                details = {**details, "research_resources": resource}
            session.add(AuditEvent(**scope, actor="engine", event=event, details=details))

    token = observer.set(persist)
    try:
        with pytest.raises(StageBudgetExhausted) as failure:
            await StructuredProvider(config, transport=httpx.MockTransport(malformed)).generate(
                "acquisition_planner",
                {"_research_stage": "coverage", "_system_prompt": "Offline"},
                SearchPlan,
            )
    finally:
        observer.reset(token)
    assert len(calls) == 1
    assert "_research_stage" not in calls[0]["messages"][-1]["content"]
    usage = failure.value.usage_metadata
    assert len(usage["usage_receipts"]) == 1 and usage["usage_receipts"][0]["usage_available"]
    assert [a["dispatched"] for a in usage["attempts"]] == [True, False]
    assert failure.value.failure_diagnostics["dispatched"] is True
    async with database.transaction() as session:
        started = list(
            await session.scalars(
                select(AuditEvent).where(
                    AuditEvent.run_id == scope["run_id"],
                    AuditEvent.event == "provider_dispatch_started",
                )
            )
        )
        assert len(started) == 1


async def test_first_dispatch_guard_has_zero_receipted_cost_and_no_retry(monkeypatch, model):
    config = load_configuration(Path("config"))
    name = config.agents["acquisition_planner"]
    config.models[name] = model.model_copy(
        update={"api_key_env": "STAGE_OFFLINE_KEY", "retries": 2}
    )
    monkeypatch.setenv("STAGE_OFFLINE_KEY", "offline-only")
    called = []

    async def deny(event, details):
        if event == "provider_dispatch_started":
            raise StageBudgetExhausted("Recorded stage cap")

    token = observer.set(deny)
    try:
        with pytest.raises(StageBudgetExhausted) as failure:
            await StructuredProvider(
                config, transport=httpx.MockTransport(lambda r: called.append(r))
            ).generate("acquisition_planner", {}, SearchPlan)
    finally:
        observer.reset(token)
    assert not called
    assert failure.value.failure_diagnostics["dispatched"] is False
    assert failure.value.usage_metadata["usage_complete"] is True
    assert failure.value.usage_metadata["actual_cost"] == 0
    assert len(failure.value.usage_metadata["attempts"]) == 1


async def test_unknown_model_cost_stays_held_until_a_late_receipt_arrives(
    database, scope, model, packed
):
    guard = ResearchStageBudget(policy(coverage={"max_model_calls": 3, "max_cost_usd": ".10"}))
    async with database.transaction() as session:
        resource = await guard.before_model(
            session,
            **scope,
            stage="coverage",
            role="acquisition_coverage",
            key="qd:coverage:unknown",
            request=packed,
            profile=model,
            available_usd=1,
        )
        session.add(
            AuditEvent(
                **scope,
                actor="engine",
                event="provider_dispatch_started",
                details={
                    "dispatch_id": "missing-model",
                    "kind": "model",
                    "provider": model.provider,
                    "model": model.model,
                    "research_resources": resource,
                    "exposure_bound": bound_model_request(packed, model),
                },
            )
        )
    async with database.transaction() as session:
        state = await guard.snapshot(session, **scope)
        assert state["stages"]["coverage"]["cost"] == Decimal(".295805")
        assert state["stages"]["coverage"]["unreconciled_dispatches"] == ["missing-model"]
        with pytest.raises(StageBudgetExhausted, match="cost ceiling"):
            await guard.before_model(
                session,
                **scope,
                stage="coverage",
                role="acquisition_coverage",
                key="qd:coverage:second",
                request=packed,
                profile=model,
                available_usd=1,
            )
        session.add(
            AuditEvent(
                **scope,
                actor="engine",
                event="provider_usage_received",
                details={
                    "dispatch_id": "missing-model",
                    "kind": "model",
                    "receipt": {
                        "provider": model.provider,
                        "actual_cost": 0.002,
                        "usage_available": True,
                    },
                },
            )
        )
    async with database.transaction() as session:
        state = await guard.snapshot(session, **scope)
        assert state["stages"]["coverage"]["cost"] == Decimal(".002")
        assert state["stages"]["coverage"]["unreconciled_dispatches"] == []
        await guard.before_model(
            session,
            **scope,
            stage="coverage",
            role="acquisition_coverage",
            key="qd:coverage:second",
            request=packed,
            profile=model,
            available_usd=1,
        )
        with pytest.raises(StageBudgetExhausted, match="native remaining"):
            await guard.before_model(
                session,
                **scope,
                stage="coverage",
                role="acquisition_coverage",
                key="qd:coverage:no-remaining-allocation",
                request=packed,
                profile=model,
            )
