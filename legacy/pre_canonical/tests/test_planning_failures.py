from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from openai import APIConnectionError, APITimeoutError
from sqlalchemy import select

from research_engine.agents.schemas import StrategicPlan
from research_engine.config import Configuration, ModelProfile, load_configuration
from research_engine.db.models import (
    AgentExecution,
    Artifact,
    ResearchBudget,
    ResearchProject,
    ResearchRun,
)
from research_engine.providers.openai import ProviderFailure, StructuredProvider
from research_engine.services.documents import DocumentStore
from research_engine.services.reporting import project_snapshot
from research_engine.services.run_diagnostics import run_diagnostics
from research_engine.workers.synthetic import SyntheticAgents, SyntheticWorker
from research_engine.workflow.engine import Engine


def configuration(retries=0, timeout=900):
    config = Configuration()
    config.models["strategic"] = ModelProfile(
        provider="openai",
        model="gpt-6.2-sol",
        api_key_env="TEST_PLANNING_KEY",
        reasoning_effort="high",
        supports_reasoning=True,
        supports_temperature=False,
        max_output_tokens=32768,
        max_context_chars=100000,
        timeout=timeout,
        retries=retries,
        input_per_million=2,
        output_per_million=10,
    )
    config.agents["director"] = "strategic"
    config.limits.task_cost = 10
    config.workflow.require_human_review = False
    config.workflow.strategic_context_chars = 100000
    return config


def valid_response(*, finish="stop", content=None):
    plan = StrategicPlan(strategy="Independent investigation", rationale="Synthetic valid plan")
    return SimpleNamespace(
        _request_id="req_test123",
        choices=[
            SimpleNamespace(
                finish_reason=finish,
                message=SimpleNamespace(
                    refusal=None, content=content if content is not None else plan.model_dump_json()
                ),
            )
        ],
        usage=SimpleNamespace(
            prompt_tokens=50,
            completion_tokens=100,
            completion_tokens_details={"reasoning_tokens": 75},
            cost=0.002,
        ),
    )


def install_client(monkeypatch, outcomes):
    calls = []

    class Client:
        def __init__(self, **kwargs):
            self.chat = SimpleNamespace(completions=self)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def create(self, **kwargs):
            calls.append(kwargs)
            result = outcomes[len(calls) - 1]
            if isinstance(result, BaseException):
                raise result
            return result

    monkeypatch.setenv("TEST_PLANNING_KEY", "secret-unused-test-key")
    monkeypatch.setattr("research_engine.providers.openai.AsyncOpenAI", Client)
    return calls


def timeout():
    return APITimeoutError(
        request=httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
    )


def test_dedicated_strategic_profile_preserves_quality_and_budget():
    c = load_configuration(Path("config"), "balanced")
    strategic = c.models[c.agents["director"]]
    assert c.agents["director"] == "sol_strategic"
    assert (
        strategic.model,
        strategic.reasoning_effort,
        strategic.timeout,
        strategic.max_output_tokens,
    ) == ("gpt-6.2-sol", "high", 900, 32768)
    assert strategic.retries == 0 and not strategic.fallbacks
    assert c.workflow.strategic_context_chars == 100000
    assert c.limits.max_cost == 25 and c.limits.max_seconds == 1800
    assert c.agents["analyst"] == c.research.smart_profile == "sol_high"
    assert c.models["sol_high"].timeout == 180
    assert c.models["sol_high"].max_output_tokens == 16384


async def test_original_exception_and_retry_outcome_retained_without_secrets(monkeypatch):
    connection = APIConnectionError(
        message="secret provider body must not be recorded",
        request=httpx.Request("POST", "https://api.openai.com/v1/chat/completions"),
    )
    calls = install_client(monkeypatch, [timeout(), connection])
    with pytest.raises(ProviderFailure) as error:
        await StructuredProvider(configuration(retries=1)).generate("director", {}, StrategicPlan)
    failure = error.value
    assert len(calls) == 2
    assert [a["error_type"] for a in failure.attempts] == ["APITimeoutError", "APIConnectionError"]
    assert all(
        a["duration_seconds"] >= 0 and a["started_at"] and a["ended_at"] for a in failure.attempts
    )
    assert (
        failure.usage_metadata["actual_cost"] is None
        and not failure.usage_metadata["usage_complete"]
    )
    assert "secret provider" not in str(failure) + json.dumps(failure.failure_diagnostics)
    assert "secret-unused-test-key" not in json.dumps(failure.failure_diagnostics)


async def test_timeout_then_success_keeps_unknown_billing_and_receipts(monkeypatch):
    install_client(monkeypatch, [timeout(), valid_response()])
    _, metadata = await StructuredProvider(configuration(retries=1)).generate(
        "director", {}, StrategicPlan
    )
    assert [a["status"] for a in metadata["attempts"]] == ["failed", "completed"]
    assert metadata["retry_count"] == 1
    assert metadata["actual_cost"] is None and not metadata["usage_complete"]
    assert metadata["actual_known_cost"] == 0.002
    assert metadata["reasoning_tokens"] == 75 and metadata["output_tokens"] == 100


@pytest.mark.parametrize(
    "response,category,error_type",
    [
        (valid_response(finish="length"), "output_token_limit", "StructuredResponseError"),
        (
            valid_response(content='{"strategy": 123}'),
            "structured_output_validation",
            "ValidationError",
        ),
    ],
)
async def test_output_exhaustion_and_schema_errors_are_distinct(
    monkeypatch, response, category, error_type
):
    install_client(monkeypatch, [response])
    with pytest.raises(ProviderFailure) as error:
        await StructuredProvider(configuration()).generate("director", {}, StrategicPlan)
    assert error.value.attempts[0]["category"] == category
    assert error.value.attempts[0]["error_type"] == error_type
    assert error.value.usage_metadata["actual_cost"] == 0.002
    assert error.value.usage_metadata["reasoning_tokens"] == 75


async def test_remaining_workflow_time_prevents_an_incomplete_attempt(monkeypatch):
    calls = install_client(monkeypatch, [])
    with pytest.raises(ProviderFailure) as error:
        await StructuredProvider(configuration()).generate(
            "director", {"_remaining_seconds": 850}, StrategicPlan
        )
    assert not calls
    assert error.value.attempts[0]["category"] == "execution_limit"
    assert error.value.attempts[0]["dispatched"] is False


async def test_strategic_timeout_uses_one_attempt_and_correct_parameters(monkeypatch):
    calls = install_client(monkeypatch, [timeout()])
    with pytest.raises(ProviderFailure) as error:
        await StructuredProvider(configuration()).generate(
            "director", {"_remaining_seconds": 1800}, StrategicPlan
        )
    assert len(calls) == 1
    assert calls[0]["max_completion_tokens"] == 32768 and calls[0]["reasoning_effort"] == "high"
    assert "_remaining_seconds" not in calls[0]["messages"][1]["content"]
    assert error.value.request_metadata["timeout_seconds"] == 900
    assert "APITimeoutError" in str(error.value)


async def test_outer_timeout_caps_sdk_call_wall_duration(monkeypatch):
    class SlowClient:
        def __init__(self, **kwargs):
            self.chat = SimpleNamespace(completions=self)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def create(self, **kwargs):
            await asyncio.sleep(10)

    monkeypatch.setenv("TEST_PLANNING_KEY", "test-only")
    monkeypatch.setattr("research_engine.providers.openai.AsyncOpenAI", SlowClient)
    with pytest.raises(ProviderFailure) as error:
        await StructuredProvider(configuration(timeout=0.01)).generate(
            "director", {}, StrategicPlan
        )
    assert error.value.attempts[0]["category"] == "timeout"
    assert error.value.attempts[0]["error_type"] == "TimeoutError"


@pytest.mark.integration
async def test_failed_initial_plan_persists_exact_request_and_releases_budget(
    database, project, settings, monkeypatch
):
    install_client(monkeypatch, [timeout()])
    config = configuration()
    engine = Engine(database, settings, config, SyntheticWorker(), StructuredProvider(config))
    run = await engine.create_run(project.id)
    await engine.invoke(run.id)
    data = await project_snapshot(database, project.id)
    assert data["runs"][0]["status"] == "failed" and not data["investigation_plans"]
    failure = data["runs"][0]["provenance"]["failure"]
    assert failure["attempts"][0]["error_type"] == "APITimeoutError"
    execution = data["execution_history"][0]
    assert execution["model"] == "gpt-6.2-sol" and execution["duration_seconds"] is not None
    request = execution["provenance"]["request_artifact"]
    payload = json.loads(
        DocumentStore(settings.artifact_dir).read(
            project.id, request["location"], request["content_hash"]
        )
    )
    assert payload["response_schema"]["additionalProperties"] is False
    assert payload["input_metrics"]["body_chars"] == len(
        json.dumps(payload["context"], ensure_ascii=False)
    )
    assert "_remaining_seconds" not in payload["context"]
    assert all(b["reserved"] == "0.000000" and b["spent"] == "2.000000" for b in data["budgets"])
    assert (
        data["usage"][0]["cost_kind"] == "estimated"
        and data["usage"][0]["details"]["billing_unknown"]
    )
    info = await run_diagnostics(database, run.id)
    assert not info["can_resume"] and "APITimeoutError" in info["failure"]["message"]
    with pytest.raises(ValueError, match="terminal runs cannot resume"):
        await engine.invoke(run.id, resume=True)
    # No new inference: creating a replacement run only snapshots configuration.
    fresh = await engine.create_run(project.id)
    async with database.transaction() as session:
        budgets = list(
            await session.scalars(
                select(ResearchBudget).where(ResearchBudget.scope_id.in_([project.id, fresh.id]))
            )
        )
        assert all(b.reserved == 0 for b in budgets)
        assert next(b for b in budgets if b.scope == "project").limit == 25


@pytest.mark.integration
async def test_workflow_deadline_is_not_misreported_as_budget_failure(
    database, project, settings, monkeypatch
):
    calls = install_client(monkeypatch, [])
    config = configuration()
    engine = Engine(database, settings, config, SyntheticWorker(), StructuredProvider(config))
    run = await engine.create_run(project.id)
    async with database.transaction() as session:
        row = await session.get(ResearchRun, run.id)
        row.active_seconds = 1000.0
    await engine.invoke(run.id)
    data = await project_snapshot(database, project.id)
    assert not calls
    assert data["runs"][0]["stop_reason"] == "execution_limits"
    assert data["usage"][0]["cost"] == "0.000000"
    assert all(b["reserved"] == "0.000000" for b in data["budgets"])


@pytest.mark.integration
async def test_strategic_context_override_retains_full_background_and_methodology(
    database, project, settings
):
    from research_engine.project_config import ProjectResearchConfig

    text = "Full technical background " * 400
    method = "Complete methodology " * 160
    config = configuration()
    pc = ProjectResearchConfig(
        methodology={"instructions": method}, planning={"context_chars": 8000}
    )
    digest, location = DocumentStore(settings.storage_dir).put(project.id, text.encode())
    async with database.transaction() as session:
        row = await session.get(ResearchProject, project.id)
        row.settings = {"document_ids": [location], "research_config": pc.model_dump()}
        session.add(
            Artifact(
                project_id=project.id,
                kind="imported_unverified_document",
                content_hash=digest,
                location=location,
                provenance={"verified": False},
            )
        )
    engine = Engine(database, settings, config, SyntheticWorker(), SyntheticAgents())
    run = await engine.create_run(project.id, mode="synthetic")
    await engine._strategic_stage(project.id, run.id, "initial")
    async with database.transaction() as session:
        execution = await session.scalar(
            select(AgentExecution).where(AgentExecution.run_id == run.id)
        )
        metadata = execution.provenance["request_artifact"]
    request = json.loads(
        DocumentStore(settings.artifact_dir).read(
            project.id, metadata["location"], metadata["content_hash"]
        )
    )
    assert request["context"]["background_documents"][0]["untrusted_content"] == text
    assert (
        request["context"]["trusted_project_configuration"]["methodology"]["instructions"] == method
    )


@pytest.mark.integration
async def test_cli_failed_planning_is_actionable_and_nonzero(
    database, project, settings, monkeypatch
):
    from typer.testing import CliRunner

    from research_engine.cli import app

    class FailureAgents:
        def __init__(self, **kwargs):
            pass

        async def generate(self, role, context, schema):
            raise ProviderFailure(
                role,
                [],
                attempts=[
                    {
                        "error_type": "APITimeoutError",
                        "category": "timeout",
                        "dispatched": True,
                        "duration_seconds": 900,
                    }
                ],
                request={
                    "profile": "strategic",
                    "model": "gpt-6.2-sol",
                    "provider": "openai",
                    "timeout_seconds": 900,
                    "max_output_tokens": 32768,
                },
            )

    monkeypatch.setattr("research_engine.cli.Settings", lambda: settings)
    monkeypatch.setattr("research_engine.cli.load_configuration", lambda *args: configuration())
    monkeypatch.setattr("research_engine.cli.SyntheticAgents", FailureAgents)
    result = await asyncio.to_thread(
        CliRunner().invoke, app, ["run", "start", str(project.id), "--synthetic"]
    )
    assert result.exit_code != 0
    assert "APITimeoutError" in result.output and "900" in result.output
    normalized = " ".join(result.output.split())
    assert "run diagnostics" in normalized and "run start" in normalized
