"""Native operation boundary tests; all HTTP is recorded and no legacy workers load."""

from __future__ import annotations

import json
import uuid
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select

from research_engine.agents.acquisition import SearchQuery
from research_engine.config import load_configuration
from research_engine.config_base import StrictModel
from research_engine.db.models import (
    AgentExecution,
    Artifact,
    AuditEvent,
    ResearchBudget,
    ResearchProject,
    ResearchTask,
    UsageRecord,
)
from research_engine.providers.diagnostics import ExecutionDeadlineError
from research_engine.providers.dispatch import observer
from research_engine.providers.openai import ProviderFailure, StructuredProvider
from research_engine.services.accounting import execution_components
from research_engine.services.acquisition_resources import StageBudgetExhausted
from research_engine.services.budgets import BudgetExhausted
from research_engine.services.operation_exposure import bound_model_request
from research_engine.services.search import TavilySearchClient
from research_engine.services.tasks import TaskRepository
from research_engine.workflow.engine import Engine, UncertainOperation


class Answer(StrictModel):
    answer: str


def response(request, value=None, *, status=200):
    if status != 200:
        return httpx.Response(
            status,
            json={"error": {"message": "Recorded unavailable", "type": "server_error"}},
            request=request,
        )
    return httpx.Response(
        200,
        headers={"x-request-id": "req_recorded_" + uuid.uuid4().hex},
        json={
            "id": "recorded",
            "object": "chat.completion",
            "created": 1,
            "model": json.loads(request.content)["model"],
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": json.dumps(value or {"answer": "valid"}),
                    },
                    "finish_reason": "stop",
                }
            ],
            "usage": {
                "prompt_tokens": 100,
                "completion_tokens": 10,
                "completion_tokens_details": {"reasoning_tokens": 2},
            },
        },
        request=request,
    )


async def seed(database, project, settings, monkeypatch, handler, *, retries=1):
    config = load_configuration(Path("config"), "balanced")
    config.agents["acquisition_planner"] = "luna_low"
    config.acquisition.enabled = True
    config.acquisition.processing_version = 2
    config.acquisition.question_driven = None
    config.workflow.require_human_review = False
    config.workflow.research_only = True
    config.limits.max_seconds = 7200
    config.research.timeout = 3600
    config.models["luna_low"].api_key_env = "CANONICAL_TEST_KEY"
    config.models["luna_low"].retries = retries
    config.models["luna_low"].timeout = 2
    monkeypatch.setenv("CANONICAL_TEST_KEY", "offline-invalid")
    agents = StructuredProvider(config, transport=httpx.MockTransport(handler))
    engine = Engine(database, settings, config, agents)
    async with database.transaction() as session:
        task, _ = await TaskRepository(session, project.id).add(
            "Recorded technical operation", estimated_cost=Decimal("5")
        )
    run = await engine.create_run(project.id, mode="live")
    async with database.transaction() as session:
        current = await session.get(ResearchTask, task.id)
        current.provenance = {"run_id": str(run.id), "reservation": "5", "approved_allocation": "5"}
        session.add(ResearchBudget(project_id=project.id, scope="task", scope_id=task.id, limit=5))
    return engine, run, task


async def operation_rows(database, run):
    async with database.transaction() as session:
        return list(
            await session.scalars(select(AgentExecution).where(AgentExecution.run_id == run.id))
        )


async def test_engine_owns_semantic_repair_receipts_and_cache(
    database, project, settings, monkeypatch
):
    calls = []

    def recorded(request):
        body = json.loads(request.content)
        calls.append(body)
        return response(request, {"answer": "invalid" if len(calls) == 1 else "valid"})

    engine, run, task = await seed(database, project, settings, monkeypatch, recorded)

    def validate(value):
        if value.answer != "valid":
            raise ValueError("answer must equal the supplied valid marker")

    context = {"marker": "valid", "registry": {"source_id": "recorded"}}
    result = await engine.agent(
        project.id,
        run.id,
        task.id,
        "recorded:repair",
        "acquisition_planner",
        Answer,
        context,
        validate=validate,
    )
    assert result.answer == "valid" and len(calls) == 2
    assert "correction" in json.loads(calls[-1]["messages"][-1]["content"].split("\n", 1)[1])
    assert context == {"marker": "valid", "registry": {"source_id": "recorded"}}
    again = await engine.agent(
        project.id,
        run.id,
        task.id,
        "recorded:repair",
        "acquisition_planner",
        Answer,
        context,
        validate=validate,
    )
    assert again == result and len(calls) == 2
    assert context == {"marker": "valid", "registry": {"source_id": "recorded"}}
    rows = await operation_rows(database, run)
    assert len(rows) == 1 and rows[0].status == "completed"
    assert rows[0].provenance["retry_policy"]["repair_used"] == 1
    assert len(rows[0].provenance["attempts"]) == 2
    async with database.transaction() as session:
        assert (
            len(
                list(
                    await session.scalars(
                        select(Artifact).where(
                            Artifact.run_id == run.id,
                            Artifact.kind == "acquisition_rejected_output",
                        )
                    )
                )
            )
            == 1
        )
        parts, unbounded = await execution_components(session, rows[0])
    assert not unbounded and parts.token_estimated == Decimal(".00003")
    # Two physical dispatches are settled once even if the same logical execution
    # later enters settlement under a new retry key.
    async with database.transaction() as session:
        active = await session.get(ResearchTask, task.id)
        await engine._settle(
            session,
            project.id,
            run.id,
            active,
            allocation=Decimal(0),
            operation_key="fixture:first",
        )
    async with database.transaction() as session:
        current = await session.get(AgentExecution, rows[0].id)
        current.retry_count += 1
    async with database.transaction() as session:
        active = await session.get(ResearchTask, task.id)
        await engine._settle(
            session,
            project.id,
            run.id,
            active,
            allocation=Decimal(0),
            operation_key="fixture:reentry",
        )
    async with database.transaction() as session:
        ledger = list(
            await session.scalars(
                select(UsageRecord)
                .where(UsageRecord.run_id == run.id)
                .order_by(UsageRecord.operation_key)
            )
        )
    assert [len(entry.details["charged_dispatch_ids"]) for entry in ledger] == [2, 0]
    assert [entry.cost for entry in ledger] == [Decimal(".00003"), Decimal(0)]


async def test_one_physical_adapter_attempt_even_when_configured_retries(monkeypatch):
    config = load_configuration(Path("config"), "balanced")
    profile = config.models[config.agents["acquisition_extractor"]]
    profile.api_key_env = "CANONICAL_TEST_KEY"
    profile.retries = 5
    monkeypatch.setenv("CANONICAL_TEST_KEY", "offline-invalid")
    calls = []

    def failed(request):
        calls.append(request)
        return response(request, status=503)

    with pytest.raises(ProviderFailure) as error:
        await StructuredProvider(config, transport=httpx.MockTransport(failed)).generate(
            "acquisition_extractor", {}, Answer
        )
    assert len(calls) == 1 and len(error.value.attempts) == 1


@pytest.mark.parametrize("kind", ["budget", "deadline"])
async def test_adapters_preserve_resource_exception_before_transport(monkeypatch, kind):
    error = (
        StageBudgetExhausted("Recorded stage ceiling")
        if kind == "budget"
        else ExecutionDeadlineError("Recorded deadline")
    )

    async def deny(event, details):
        if event == "provider_dispatch_started":
            raise error

    config = load_configuration(Path("config"), "balanced")
    profile = config.models[config.agents["acquisition_extractor"]]
    profile.api_key_env = "CANONICAL_TEST_KEY"
    monkeypatch.setenv("CANONICAL_TEST_KEY", "offline-invalid")
    monkeypatch.setenv("TAVILY_API_KEY", "offline-invalid")
    calls = []
    token = observer.set(deny)
    try:
        with pytest.raises(type(error)) as model_error:
            await StructuredProvider(
                config, transport=httpx.MockTransport(lambda req: calls.append(req))
            ).generate("acquisition_extractor", {}, Answer)
        query = SearchQuery(
            query="Recorded original",
            requirement_ids=["req-1"],
            language="en",
            jurisdiction="Example",
            source_type="original",
            intent="original",
        )
        with pytest.raises(type(error)) as search_error:
            await TavilySearchClient(
                "TAVILY_API_KEY", transport=httpx.MockTransport(lambda req: calls.append(req))
            ).search(query, config.acquisition, 0.008)
    finally:
        observer.reset(token)
    assert model_error.value is search_error.value is error
    assert not calls and error.failure_diagnostics["dispatched"] is False


async def test_engine_retries_transport_within_one_logical_operation(
    database, project, settings, monkeypatch
):
    calls = []

    def recorded(request):
        calls.append(request)
        if len(calls) == 1:
            raise httpx.RemoteProtocolError("Recorded connection loss", request=request)
        return response(request)

    engine, run, task = await seed(database, project, settings, monkeypatch, recorded)
    result = await engine.agent(
        project.id, run.id, task.id, "recorded:transport", "acquisition_planner", Answer, {}
    )
    assert result.answer == "valid" and len(calls) == 2
    row = (await operation_rows(database, run))[0]
    assert row.provenance["retry_policy"]["transport_used"] == 1
    assert len(row.provenance["attempts"]) == 2
    async with database.transaction() as session:
        parts, unbounded = await execution_components(session, row)
    assert not unbounded and parts.unreconciled > 0 and parts.contingency > 0
    assert parts.token_estimated == Decimal(".000015")
    assert parts.unknown_components


async def test_started_operation_rehydrates_receipted_result_without_dispatch(
    database, project, settings, monkeypatch
):
    calls = []

    def recorded(request):
        calls.append(request)
        return response(request)

    engine, run, task = await seed(database, project, settings, monkeypatch, recorded)
    first = await engine.agent(
        project.id, run.id, task.id, "recorded:crash", "acquisition_planner", Answer, {}
    )
    row = (await operation_rows(database, run))[0]
    async with database.transaction() as session:
        current = await session.get(AgentExecution, row.id)
        current.status = "started"
        current.output = None
    recovered = await engine.agent(
        project.id, run.id, task.id, "recorded:crash", "acquisition_planner", Answer, {}
    )
    assert recovered == first and len(calls) == 1
    assert (await operation_rows(database, run))[0].provenance["receipt_recovered"]


def test_exposure_uses_bundled_limits_without_incident_directory(monkeypatch, tmp_path):
    config = load_configuration(Path("config"), "balanced")
    profile = config.models["luna_low"]
    request = {
        "provider": profile.provider,
        "model": profile.model,
        "context": {},
        "system_prompt": "Recorded",
        "response_schema": {"type": "object"},
        "input_metrics": {"schema_name": "Answer"},
    }
    monkeypatch.chdir(tmp_path)
    bound = bound_model_request(request, profile)
    assert bound is not None and bound["missing_receipt"]
    assert Decimal(bound["unreconciled_upper_bound"]) > 0


async def test_central_repair_stage_cap_preserves_the_first_receipt(
    database, project, settings, monkeypatch
):
    from research_engine.acquisition_resources_config import ResearchStagePolicy, StageLimit

    calls = []

    def recorded(request):
        calls.append(request)
        return response(request, {"answer": "invalid"})

    engine, run, task = await seed(database, project, settings, monkeypatch, recorded)
    engine.config.acquisition.question_driven = ResearchStagePolicy(
        enabled=True,
        stages={"coverage": StageLimit(max_model_calls=1, max_cost_usd=Decimal(".20"))},
        protected_stages=[],
    )

    def validate(value):
        if value.answer != "valid":
            raise ValueError("Recorded semantic correction required")

    with pytest.raises(StageBudgetExhausted) as error:
        await engine.agent(
            project.id,
            run.id,
            task.id,
            "qd:coverage:stage-cap",
            "acquisition_planner",
            Answer,
            {"_research_stage": "coverage"},
            validate=validate,
        )
    assert len(calls) == 1
    assert len(error.value.usage_metadata["usage_receipts"]) == 1
    assert error.value.usage_metadata["accounted_cost"] == pytest.approx(0.000015)
    assert error.value.failure_diagnostics["dispatched"] is True
    async with database.transaction() as session:
        starts = list(
            await session.scalars(
                select(AuditEvent).where(
                    AuditEvent.run_id == run.id, AuditEvent.event == "provider_dispatch_started"
                )
            )
        )
    assert len(starts) == 1


async def test_started_dispatched_unknown_operation_stays_blocked(
    database, project, settings, monkeypatch
):
    calls = []

    def recorded(request):
        calls.append(request)
        raise httpx.RemoteProtocolError("Recorded lost response", request=request)

    engine, run, task = await seed(database, project, settings, monkeypatch, recorded, retries=0)
    with pytest.raises(ProviderFailure):
        await engine.agent(
            project.id, run.id, task.id, "recorded:unknown", "acquisition_planner", Answer, {}
        )
    row = (await operation_rows(database, run))[0]
    async with database.transaction() as session:
        current = await session.get(AgentExecution, row.id)
        current.status = "started"
    with pytest.raises(UncertainOperation):
        await engine.agent(
            project.id, run.id, task.id, "recorded:unknown", "acquisition_planner", Answer, {}
        )
    assert len(calls) == 1


async def test_started_without_dispatch_can_restart_and_preserves_audit(
    database, project, settings, monkeypatch
):
    calls = []

    def recorded(request):
        calls.append(request)
        return response(request)

    engine, run, task = await seed(database, project, settings, monkeypatch, recorded)
    async with database.transaction() as session:
        session.add(
            AgentExecution(
                project_id=project.id,
                run_id=run.id,
                task_id=task.id,
                agent="acquisition_planner",
                operation_key=f"{task.id}:recorded:before-dispatch",
                status="started",
            )
        )
    value = await engine.agent(
        project.id, run.id, task.id, "recorded:before-dispatch", "acquisition_planner", Answer, {}
    )
    assert value.answer == "valid" and len(calls) == 1
    async with database.transaction() as session:
        assert await session.scalar(
            select(AuditEvent.id).where(
                AuditEvent.run_id == run.id,
                AuditEvent.event == "operation_restart_without_dispatch",
            )
        )


async def planning_seed(database, project, settings, monkeypatch, handler):
    config = load_configuration(Path("config"), "balanced")
    config.workflow.research_only = False
    config.limits.task_cost = 2
    config.limits.max_seconds = 7200
    config.research.timeout = 3600
    for profile in config.models.values():
        profile.api_key_env = "CANONICAL_TEST_KEY"
        profile.retries = 1
        profile.timeout = 2
    monkeypatch.setenv("CANONICAL_TEST_KEY", "offline-invalid")
    engine = Engine(
        database,
        settings,
        config,
        StructuredProvider(config, transport=httpx.MockTransport(handler)),
    )
    return engine, await engine.create_run(project.id, mode="live")


@pytest.mark.parametrize("kind", ["director", "synthesis"])
async def test_run_level_resource_guard_preserves_prior_paid_receipt(
    database, project, settings, monkeypatch, kind
):
    from research_engine.db.models import UsageRecord

    calls = []

    def malformed(request):
        calls.append(request)
        return response(request, {"invalid": "recorded semantic output"})

    engine, run = await planning_seed(database, project, settings, monkeypatch, malformed)
    ordinary = engine._operation_preflight

    async def guard_after_receipt(*args, **kwargs):
        await ordinary(*args, **kwargs)
        async with database.transaction() as session:
            receipt = await session.scalar(
                select(AuditEvent.id).where(
                    AuditEvent.run_id == run.id, AuditEvent.event == "provider_usage_received"
                )
            )
        if receipt:
            raise BudgetExhausted("Recorded resource guard after a known paid response")

    monkeypatch.setattr(engine, "_operation_preflight", guard_after_receipt)
    if kind == "director":
        await engine._strategic_stage(project.id, run.id, "initial")
        key = f"{run.id}:initial"
    else:
        await engine._strategic_synthesis(project.id, run.id, "initial", {"recorded": True})
        key = f"synthesis:{run.id}:initial"
    assert len(calls) == 1
    rows = await operation_rows(database, run)
    assert len(rows) == 1 and rows[0].error == "BudgetExhausted"
    async with database.transaction() as session:
        usage = await session.scalar(
            select(UsageRecord).where(
                UsageRecord.run_id == run.id, UsageRecord.operation_key == key
            )
        )
        budgets = list(
            await session.scalars(
                select(ResearchBudget).where(ResearchBudget.project_id == project.id)
            )
        )
    rate = engine.config.models[engine.config.agents[kind]]
    expected = Decimal(
        str((100 * rate.input_per_million + 10 * rate.output_per_million) / 1_000_000)
    )
    assert usage.cost == expected.quantize(Decimal(".000001"))
    assert Decimal(usage.details["accounting"]["token_estimated"]) == expected
    assert usage.details["accounting"]["unreconciled"] == "0"
    assert len(usage.details["charged_execution_ids"]) == 1
    assert all(b.spent == usage.cost and b.reserved == 0 for b in budgets)
    if kind == "director":
        await engine._strategic_stage(project.id, run.id, "initial")
    else:
        await engine._strategic_synthesis(project.id, run.id, "initial", {"recorded": True})
    assert len(calls) == 1  # The closed ledger key cannot authorize another paid attempt.


@pytest.mark.parametrize("kind", ["director", "synthesis"])
async def test_run_level_local_failure_releases_reservation_without_provider_exposure(
    database, project, settings, monkeypatch, kind
):
    from research_engine.db.models import UsageRecord

    calls = []
    engine, run = await planning_seed(
        database, project, settings, monkeypatch, lambda req: calls.append(req)
    )

    async def local_failure(*args, **kwargs):
        raise ValueError("Recorded local input construction failure")

    monkeypatch.setattr(engine, "agent", local_failure)
    if kind == "director":
        await engine._strategic_stage(project.id, run.id, "initial")
        key = f"{run.id}:initial"
    else:
        await engine._strategic_synthesis(project.id, run.id, "initial", {})
        key = f"synthesis:{run.id}:initial"
    async with database.transaction() as session:
        usage = await session.scalar(
            select(UsageRecord).where(
                UsageRecord.run_id == run.id, UsageRecord.operation_key == key
            )
        )
        budgets = list(
            await session.scalars(
                select(ResearchBudget).where(ResearchBudget.project_id == project.id)
            )
        )
    assert not calls and usage.cost == 0
    assert usage.details["charged_execution_ids"] == []
    assert not usage.details["accounting"]["unknown_components"]
    assert all(b.spent == 0 and b.reserved == 0 for b in budgets)


async def test_uncertain_director_retains_reservation_for_review(
    database, project, settings, monkeypatch
):
    from research_engine.db.models import HumanReview, UsageRecord

    engine, run = await planning_seed(database, project, settings, monkeypatch, lambda req: None)

    async def uncertain(*args, **kwargs):
        raise UncertainOperation("Recorded dispatch without a recoverable receipt")

    monkeypatch.setattr(engine, "agent", uncertain)
    await engine._strategic_stage(project.id, run.id, "initial")
    async with database.transaction() as session:
        assert not await session.scalar(select(UsageRecord.id).where(UsageRecord.run_id == run.id))
        assert await session.scalar(
            select(HumanReview.id).where(
                HumanReview.run_id == run.id, HumanReview.review_key == "uncertain-planning:initial"
            )
        )
        budgets = list(
            await session.scalars(
                select(ResearchBudget).where(ResearchBudget.project_id == project.id)
            )
        )
    assert all(b.reserved == 2 and b.spent == 0 for b in budgets)


async def test_coverage_local_labels_are_bound_to_the_exact_physical_request(
    database, project, settings, monkeypatch
):
    from research_engine.agents.answers import QuestionAssessment

    calls = []

    def recorded(http):
        wire = json.loads(json.loads(http.content)["messages"][-1]["content"].split("\n", 1)[1])
        assert [e["id"] for r in wire["support"] for e in r["evidence"]] == ["E1"]
        assert "reference_bindings" not in wire
        calls.append(wire)
        return response(
            http,
            dict(
                requirement_id="r",
                state="partial",
                provisional_answer="Fixture premise",
                supporting_evidence_ids=["E1"],
                gaps=[],
                followup_queries=[],
                additional_research_justified=False,
            ),
        )

    engine, run, task = await seed(database, project, settings, monkeypatch, recorded)
    engine.config.agents["acquisition_coverage"] = "luna_low"
    ids = [str(uuid.uuid4()) for _ in range(2)]

    async def invoke(index, *, owner=project.id):
        return await engine.agent(
            owner,
            run.id,
            task.id,
            f"qd:local-{index}",
            "acquisition_coverage",
            QuestionAssessment,
            {"support": [{"evidence": [{"id": ids[index]}]}]},
        )

    for index in range(2):
        assert (await invoke(index)).supporting_evidence_ids == [ids[index]]
    async with database.transaction() as session:
        other = ResearchProject(name=f"scope-test-{uuid.uuid4()}")
        session.add(other)
        await session.flush()
    try:
        with pytest.raises(ValueError, match="different project"):
            await invoke(0, owner=other.id)
    finally:
        async with database.transaction() as session:
            await session.delete(await session.get(ResearchProject, other.id))
    rows = sorted(await operation_rows(database, run), key=lambda r: r.operation_key)
    async with database.transaction() as session:
        first = await session.get(AgentExecution, rows[0].id)
        first.status = "started"
        first.output = None
    assert (await invoke(0)).supporting_evidence_ids == [ids[0]]
    async with database.transaction() as session:
        first = await session.get(AgentExecution, rows[0].id)
        first.status = "started"
        first.output = None
        # Both physical requests say E1. The wrong frozen request must still fail.
        first.provenance = {
            **first.provenance,
            "request_artifact": rows[1].provenance["request_artifact"],
        }
    with pytest.raises(UncertainOperation):
        await invoke(0)
    assert len(calls) == 2
