"""Initial planning cannot consume the final question-assessment allowance."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select
from test_canonical_operations import Answer, response, seed

from research_engine.acquisition_resources_config import ResearchStagePolicy, StageLimit
from research_engine.config import load_configuration
from research_engine.db.models import AuditEvent, ResearchRun
from research_engine.providers.diagnostics import ExecutionDeadlineError, OperationValidationError
from research_engine.services.acquisition_resources import ResearchStageBudget, StageBudgetExhausted
from research_engine.services.budgets import BudgetExhausted
from research_engine.services.tasks import TaskRepository


@pytest.fixture
async def capacity_scope(database, project):
    async with database.transaction() as session:
        task, _ = await TaskRepository(session, project.id).add(
            "Fictional coverage resource fixture"
        )
        run = ResearchRun(
            project_id=project.id, config_hash="coverage-capacity-fixture", settings={}
        )
        session.add(run)
        await session.flush()
    return {"project_id": project.id, "run_id": run.id, "task_id": task.id}


def setup_guard():
    config = load_configuration(Path("config"), "benchmark")
    profile = config.models[config.acquisition.coverage_profile]
    guard = ResearchStageBudget(config.acquisition.question_driven)
    request = {
        "context": {"_coverage_phase": "initial", "_coverage_required_calls": 3},
        "system_prompt": "Assess fictional evidence.",
        "response_schema": {"type": "object"},
    }
    return guard, profile, request


async def dispatch(database, scope, guard, profile, request, key):
    async with database.transaction() as session:
        resource = await guard.before_model(
            session,
            **scope,
            stage="coverage",
            role="acquisition_coverage",
            key=key,
            request=request,
            profile=profile,
            available_usd=Decimal(".50"),
        )
        session.add(
            AuditEvent(
                **scope,
                actor="test",
                event="provider_dispatch_started",
                details={
                    "dispatch_id": key,
                    "kind": "model",
                    "provider": profile.provider,
                    "model": profile.model,
                    "research_resources": resource,
                },
            )
        )
        session.add(
            AuditEvent(
                **scope,
                actor="test",
                event="provider_usage_received",
                details={
                    "dispatch_id": key,
                    "kind": "model",
                    "receipt": {"usage_available": True, "actual_cost": 0.0001},
                },
            )
        )
    return resource


@pytest.mark.parametrize("phase", ["initial", "progress"])
async def test_assessments_preserve_closing_capacity_without_reset(database, capacity_scope, phase):
    guard, profile, request = setup_guard()
    request["context"]["_coverage_phase"] = phase
    for i in range(3):
        resource = await dispatch(
            database, capacity_scope, guard, profile, request, f"initial:repair:{i}"
        )
        assert resource["reserved_reassessment_calls"] == 3
        assert Decimal(resource["reserved_reassessment_cost"]) > 0
    with pytest.raises(StageBudgetExhausted, match="preserve post-verification"):
        await dispatch(database, capacity_scope, guard, profile, request, "initial:next-question")
    request["context"]["_coverage_phase"] = "final"
    for i in range(3):
        resource = await dispatch(database, capacity_scope, guard, profile, request, f"final:{i}")
        assert resource["reserved_reassessment_calls"] == 0
    with pytest.raises(StageBudgetExhausted, match="ceiling reached"):
        await dispatch(database, capacity_scope, guard, profile, request, "final:extra")
    async with database.transaction() as session:
        snapshot = await guard.snapshot(session, **capacity_scope)
    assert snapshot["stages"]["coverage"]["model_calls"] == 6
    assert snapshot["stages"]["coverage"]["cost"] == Decimal(".0006")
    assert guard.policy.stages["coverage"].max_model_calls == 6


async def test_initial_money_reserve_protects_larger_final_evidence_requests(
    database, capacity_scope
):
    guard, profile, request = setup_guard()
    guard.policy.stages["coverage"].max_cost_usd = Decimal(".05")
    with pytest.raises(StageBudgetExhausted, match="protected reassessment capacity"):
        await dispatch(database, capacity_scope, guard, profile, request, "initial:money")
    request["context"]["_coverage_phase"] = "final"
    await dispatch(database, capacity_scope, guard, profile, request, "final:money")


async def test_semantic_repairs_are_subject_to_stage_and_global_final_reserve(
    database, project, settings, monkeypatch
):
    calls = []

    def model(request):
        calls.append(request)
        return response(request, {"answer": "invalid" if len(calls) <= 3 else "valid"})

    engine, run, task = await seed(database, project, settings, monkeypatch, model, retries=0)
    engine.config.models["luna_low"].max_context_chars = 28000
    engine.config.models["luna_low"].max_output_tokens = 8192
    engine.config.acquisition.coverage_profile = "luna_low"
    engine.config.agents["acquisition_coverage"] = "luna_low"
    engine.config.acquisition.question_driven = ResearchStagePolicy(
        enabled=True,
        stages={"coverage": StageLimit(max_model_calls=6, max_cost_usd=Decimal(".06"))},
        protected_stages=[],
    )
    engine.config.acquisition.max_model_calls = 6

    def validate(value):
        if value.answer != "valid":
            raise ValueError("Recorded recoverable invalid reference")

    initial = {"_coverage_phase": "initial", "_coverage_required_calls": 3}
    with pytest.raises(OperationValidationError):
        await engine.agent(
            project.id,
            run.id,
            task.id,
            "qd:coverage:initial",
            "acquisition_coverage",
            Answer,
            initial,
            validate=validate,
        )
    assert len(calls) == 3  # First attempt plus the same bounded two corrections.
    with pytest.raises(BudgetExhausted, match="protected coverage reassessment"):
        await engine.agent(
            project.id,
            run.id,
            task.id,
            "extraction:optional",
            "acquisition_planner",
            Answer,
            {"_coverage_required_calls": 3},
            validate=validate,
        )
    assert len(calls) == 3
    for i in range(3):
        result = await engine.agent(
            project.id,
            run.id,
            task.id,
            f"qd:coverage:final:{i}",
            "acquisition_coverage",
            Answer,
            {"_coverage_phase": "final", "_coverage_required_calls": 3},
            validate=validate,
        )
        assert result.answer == "valid"
    assert len(calls) == 6
    async with database.transaction() as session:
        starts = list(
            await session.scalars(
                select(AuditEvent).where(
                    AuditEvent.run_id == run.id, AuditEvent.event == "provider_dispatch_started"
                )
            )
        )
    assert len(starts) == 6


async def test_active_deadline_preserves_final_full_quality_attempt_time(
    database, project, settings, monkeypatch
):
    calls = []

    def model(request):
        calls.append(request)
        return response(request)

    engine, run, task = await seed(database, project, settings, monkeypatch, model, retries=0)
    engine.config.models["luna_low"].timeout = 1
    engine.config.acquisition.coverage_profile = "luna_low"
    engine.config.research.timeout = 3
    with pytest.raises(ExecutionDeadlineError, match="preserve post-verification coverage time"):
        await engine.agent(
            project.id,
            run.id,
            task.id,
            "extraction:too-late",
            "acquisition_planner",
            Answer,
            {"_coverage_required_calls": 3},
        )
    assert not calls
    result = await engine.agent(
        project.id,
        run.id,
        task.id,
        "coverage:remaining-time",
        "acquisition_planner",
        Answer,
        {"_coverage_phase": "final", "_coverage_required_calls": 3},
    )
    assert result.answer == "valid" and len(calls) == 1


async def test_final_correction_leaves_first_attempts_for_other_criteria(
    database, project, settings, monkeypatch
):
    calls = []

    def model(request):
        calls.append(request)
        return response(request, {"answer": "invalid" if len(calls) == 1 else "valid"})

    engine, run, task = await seed(database, project, settings, monkeypatch, model, retries=0)
    engine.config.agents["acquisition_coverage"] = "luna_low"
    engine.config.acquisition.coverage_profile = "luna_low"
    engine.config.acquisition.question_driven = ResearchStagePolicy(
        enabled=True,
        stages={"coverage": StageLimit(max_model_calls=3, max_cost_usd=Decimal(".25"))},
        protected_stages=[],
    )

    def validate(value):
        if value.answer != "valid":
            raise ValueError("Invalid evidence reference")

    for i in range(3):
        attempt = engine.agent(
            project.id,
            run.id,
            task.id,
            f"qd:coverage:final:{i}",
            "acquisition_coverage",
            Answer,
            {"_coverage_phase": "final", "_coverage_required_calls": 2 - i},
            validate=validate,
        )
        if i == 0:
            with pytest.raises(StageBudgetExhausted) as error:
                await attempt
            assert isinstance(error.value.__cause__, OperationValidationError)
        else:
            assert (await attempt).answer == "valid"
    assert len(calls) == 3
