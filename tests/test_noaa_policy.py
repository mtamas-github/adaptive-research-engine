"""Recorded NOAA policy rejection replay. All HTTP is offline; no findings are invented."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import socket
from pathlib import Path

import httpx
import pytest
import yaml
from sqlalchemy import select

from research_engine.agents.answers import QuestionAssessment
from research_engine.config import load_configuration
from research_engine.db.models import AgentExecution, AuditEvent, ResearchBudget
from research_engine.project_config import ProjectResearchConfig
from research_engine.providers.openai import StructuredProvider
from research_engine.services import answers
from research_engine.services.acquisition import EvidenceAcquisition
from research_engine.services.importing import ProjectSpec
from research_engine.services.retrieval import SafeRetriever, UnsafeURL
from research_engine.services.tasks import TaskRepository
from research_engine.workflow.engine import Engine

FIXTURES = Path(__file__).parent / "fixtures/canonical-noaa-policy"
DOMAIN = "oceanservice.noaa.gov"


@pytest.fixture
async def noaa(database, project, settings, monkeypatch):
    config = load_configuration(Path("config"), "benchmark")
    spec = ProjectSpec.model_validate(
        yaml.safe_load(
            await asyncio.to_thread(
                (Path(__file__).parent / "fixtures/canonical-noaa-policy/project.yaml").read_text
            )
        )
    )
    pc = ProjectResearchConfig.model_validate(
        {k: getattr(spec, k) for k in ProjectResearchConfig.model_fields}
    )
    monkeypatch.setenv("OPENAI_API_KEY", "offline-invalid")
    calls, fetches = [], []
    recorded = json.loads((FIXTURES / "response.json").read_text())

    def model(request):
        body = json.loads(request.content)
        context = json.loads(body["messages"][-1]["content"].split("\n", 1)[1])
        calls.append(context)
        value = copy.deepcopy(recorded)
        # req-1 is the exact rejected response. Other requirements use explicitly
        # simulated identifier adaptations, never simulated scientific findings.
        value["requirement_id"] = context["requirement_id"]
        for q in value["followup_queries"]:
            q["requirement_ids"] = [context["requirement_id"]]
        return httpx.Response(
            200,
            json={
                "id": "offline-policy-replay",
                "object": "chat.completion",
                "created": 1,
                "model": body["model"],
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": json.dumps(value)},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 1000, "completion_tokens": 500},
            },
            request=request,
        )

    async def resolver(*args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]

    def document(request):
        fetches.append(request.url.path)
        return httpx.Response(
            200,
            headers={"content-type": "text/html"},
            text="<p>OFFLINE permission transport fixture; this is not NOAA scientific evidence.</p>",
            request=request,
        )

    engine = Engine(
        database, settings, config, StructuredProvider(config, transport=httpx.MockTransport(model))
    )
    engine.acquisition_retriever = SafeRetriever(
        transport=httpx.MockTransport(document), resolver=resolver
    )
    objective = spec.objectives[0]
    async with database.transaction() as session:
        row = await session.get(type(project), project.id)
        row.settings = {
            "research_config": pc.model_dump(mode="json"),
            "documentation": spec.documentation,
        }
        task, _ = await TaskRepository(session, project.id).add(
            objective.text,
            estimated_cost=config.limits.task_cost,
            completion_criteria="; ".join(c.text for c in objective.acceptance_criteria),
        )
    run = await engine.create_run(project.id)
    async with database.transaction() as session:
        row = await TaskRepository(session, project.id).get(task.id)
        row.provenance = {"reservation": "0.50", "run_id": str(run.id)}
        session.add(
            ResearchBudget(
                project_id=project.id, scope="task", scope_id=task.id, limit=config.limits.task_cost
            )
        )
    c = EvidenceAcquisition(engine, project.id, run.id, task.id)
    brief = {
        "question": objective.text,
        "completion_criteria": task.completion_criteria,
        "evidence_requirements": [v.text for v in objective.acceptance_criteria],
    }
    await c.load_inputs(brief, [], pc)
    return c, pc, calls, fetches, resolver


async def test_actual_benchmark_recorded_response_passes_production_planning_before_acquisition(
    noaa, database
):
    c, pc, calls, fetches, _ = noaa
    assert (
        hashlib.sha256((FIXTURES / "response.json").read_bytes()).hexdigest()
        == "323a5f40fbb43a387a11b04922992348d5a2d1be75c82c132f2f61341ae2fb62"
    )
    result = await answers.assess_questions(c, pc)
    assert len(calls) == 2  # Two substantive criteria; combined completion is derived.
    assert calls[0]["source_policy"]["usable_original_domains"] == [DOMAIN]
    assert calls[0]["source_policy"]["access_denied_domains"] == []
    assert c._domain_can_process(DOMAIN.upper())
    assert "most specific rule" in calls[0]["source_policy"]["instruction"]
    recorded = QuestionAssessment.model_validate_json((FIXTURES / "response.json").read_bytes())
    assert result["requirements"][0]["provisional_answer"] == recorded.provisional_answer
    assert result["requirements"][0]["additional_research_justified"]
    for q in recorded.followup_queries:
        c.validate_query(q)
        assert q.restricted_domains == [DOMAIN]
        effective, _ = c._effective_search(q)
        assert effective.preferred_domains == [DOMAIN]
    for url in c.config.scope.known_original_urls:
        await c.acquire(url, "Offline permission replay")
    assert fetches == ["/facts/tides.html", "/facts/tidescurrents.html"]
    assert len(await c.usable_sources()) == 2
    await c.acquire(f"https://{DOMAIN}/facts/other.html", "Blocked unrelated path")
    assert len(fetches) == 2
    assert any(r.status == "rejected" for r in c.documents.values())
    async with database.transaction() as session:
        operations = list(
            await session.scalars(
                select(AgentExecution).where(
                    AgentExecution.run_id == c.run_id,
                    AgentExecution.agent == "acquisition_coverage",
                )
            )
        )
    assert len(operations) == 2
    assert all(
        e.status == "completed" and e.provenance["retry_policy"]["repair_used"] == 0
        for e in operations
    )


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/facts/other.html",
        "/facts/tides.html-not-reviewed",
        "/facts/tides.html/unrelated",
        "/facts/tidescurrents.html-extra",
        "/facts/tides.html%2Funrelated",
    ],
)
async def test_path_exceptions_never_authorize_other_paths(noaa, path):
    c, *_ = noaa
    assert c._domain_can_process(DOMAIN)
    with pytest.raises(UnsafeURL):
        c.config.check_access(f"https://{DOMAIN}{path}")


async def test_directory_grant_keeps_prefix_semantics_and_specific_denial_wins(noaa):
    c, *_ = noaa
    allow = c.config.permissions[-1].model_copy(update={"path_prefixes": ["/reviewed/"]})
    deny = c.config.permissions[0].model_copy(update={"path_prefixes": ["/reviewed/private/"]})
    c.config.permissions.extend([allow, deny])
    c.config.check_access(f"https://{DOMAIN}/reviewed/original.html")
    with pytest.raises(UnsafeURL):
        c.config.check_access(f"https://{DOMAIN}/reviewed/private/original.html")
    with pytest.raises(UnsafeURL):
        c.config.check_access(f"https://{DOMAIN}/reviewed-lookalike/original.html")


async def test_redirect_into_unreviewed_noaa_path_stays_blocked(noaa):
    c, _, _, _, resolver = noaa
    destinations = []

    def redirect(request):
        destinations.append(request.url.path)
        return httpx.Response(
            302, headers={"location": f"https://{DOMAIN}/facts/unreviewed.html"}, request=request
        )

    retriever = SafeRetriever(
        transport=httpx.MockTransport(redirect), resolver=resolver, url_guard=c.config.check_access
    )
    with pytest.raises(UnsafeURL):
        await retriever.retrieve_document(c.config.scope.known_original_urls[0])
    assert destinations == ["/facts/tides.html"]


async def test_impossible_required_policy_fails_before_coverage_dispatch(noaa, database):
    c, pc, calls, *_ = noaa
    c.config.permissions = c.config.permissions[:1]  # Deliberately invalid local copy.
    with pytest.raises(PermissionError, match="mandatory search domains"):
        await answers.assess_questions(c, pc)
    assert calls == []
    async with database.transaction() as session:
        events = list(
            await session.scalars(
                select(AuditEvent).where(
                    AuditEvent.run_id == c.run_id, AuditEvent.event == "provider_dispatch_started"
                )
            )
        )
    assert events == []


async def test_deterministic_policy_exception_is_not_a_semantic_correction(noaa, database):
    c, _, calls, *_ = noaa
    request = json.loads((FIXTURES / "request.json").read_text())

    def deny(value):
        raise PermissionError("Reviewed source policy forbids this original")

    with pytest.raises(PermissionError, match="Reviewed source policy"):
        await c.model(
            "policy-error",
            "acquisition_coverage",
            QuestionAssessment,
            request["context"],
            validate=deny,
        )
    assert len(calls) == 1
    async with database.transaction() as session:
        execution = await session.scalar(
            select(AgentExecution).where(
                AgentExecution.run_id == c.run_id, AgentExecution.agent == "acquisition_coverage"
            )
        )
    assert execution.error == "PermissionError"
    assert execution.provenance["retry_policy"]["repair_used"] == 0
    assert execution.provenance["failure"]["category"] == "source_policy_configuration"
