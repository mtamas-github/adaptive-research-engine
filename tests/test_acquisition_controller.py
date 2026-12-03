"""Canonical controller regressions: local fixtures, no provider/network requests."""

from __future__ import annotations

import json
from types import SimpleNamespace as N

import pytest
from sqlalchemy import select

from research_engine.acquisition_config import AcquisitionScope, SourcePermission
from research_engine.agents.acquisition import (
    InvestigationInput,
    SearchPage,
    SearchQuery,
    SearchResult,
)
from research_engine.config import Configuration, ModelProfile
from research_engine.db.models import AgentExecution, ResearchRun
from research_engine.project_config import ProjectResearchConfig
from research_engine.services import acquisition
from research_engine.services.acquisition import PROTOCOL, EvidenceAcquisition
from research_engine.services.acquisition_resources import StageBudgetExhausted
from research_engine.services.acquisition_store import digest
from research_engine.services.documents import DocumentStore
from research_engine.services.tasks import TaskRepository


class LocalRetriever:
    def __init__(self):
        self.calls = []

    async def retrieve_document(self, url):
        self.calls.append(url)
        return N(
            content=b"Authored synthetic original text for native controller testing. " * 6,
            final_url=url,
            license_urls=[],
            redirects=[],
            media_type="text/plain",
        )


class LocalSearch:
    def __init__(self):
        self.calls = []
        self.fail_after = None
        self.results = []

    async def search(self, query, config, rate):
        self.calls.append((query, config))
        if self.fail_after is not None and len(self.calls) > self.fail_after:
            raise StageBudgetExhausted("SIMULATED acquisition dispatch ceiling")
        return SearchPage(results=list(self.results)), {
            "provider": "offline-fixture",
            "actual_cost": 0,
            "usage_complete": True,
        }


@pytest.fixture
async def controller(database, project, tmp_path):
    config = Configuration()
    config.acquisition.scope = AcquisitionScope(languages=["en"], jurisdictions=["Fixture"])
    config.acquisition.permissions = [
        SourcePermission(
            domain="fixture.example.org",
            full_document=True,
            authority="primary",
            permission_basis="Authored synthetic fixture",
        ),
        SourcePermission(
            domain="metadata.example.org",
            access=True,
            processing=False,
            passages=False,
            permission_basis="Metadata only; body processing not approved",
        ),
        SourcePermission(
            domain="denied.example.org",
            access=False,
            processing=False,
            passages=False,
            permission_basis="Access unavailable under reviewed fixture policy",
        ),
    ]
    config.models["fixture"] = ModelProfile(
        provider="openai", model="offline-fixture", api_key_env="UNUSED_FIXTURE_KEY"
    )
    config.agents["acquisition_coverage"] = "fixture"
    config.acquisition.coverage_profile = "fixture"
    retriever, search = LocalRetriever(), LocalSearch()
    engine = N(
        db=database,
        config=config,
        documents=DocumentStore(tmp_path / "originals"),
        artifacts=DocumentStore(tmp_path / "artifacts"),
        acquisition_retriever=retriever,
        search_client=search,
    )
    async with database.transaction() as session:
        task, _ = await TaskRepository(session, project.id).add("Canonical offline fixture task")
        run = ResearchRun(
            project_id=project.id,
            mode="live",
            status="running",
            config_hash=config.fingerprint(),
            settings=config.model_dump(mode="json"),
        )
        session.add(run)
        await session.flush()
        run_id = run.id

    async def operation(
        project_id, run_id, task_id, key, role, schema, call, *, request=None, **kwargs
    ):
        async with database.transaction() as session:
            existing = await session.scalar(
                select(AgentExecution).where(
                    AgentExecution.run_id == run_id, AgentExecution.operation_key == key
                )
            )
            if existing:
                return schema.model_validate(existing.output)
        value, metadata = await call()
        content_hash, location = engine.artifacts.put(
            project_id, json.dumps(request or {}).encode()
        )
        async with database.transaction() as session:
            session.add(
                AgentExecution(
                    project_id=project_id,
                    run_id=run_id,
                    task_id=task_id,
                    agent=role,
                    operation_key=key,
                    status="completed",
                    output=value.model_dump(mode="json"),
                    provenance={
                        **metadata,
                        "request_artifact": {"location": location, "content_hash": content_hash},
                    },
                )
            )
        return value

    engine.operation = operation
    result = EvidenceAcquisition(engine, project.id, run_id, task.id)
    result.requirements = {
        "req-1": "Original fixture requirement",
        "completion": "Fixture coverage",
    }
    return result


def query(**updates):
    return SearchQuery(
        query="Current original fixture law",
        requirement_ids=["req-1"],
        language="en",
        jurisdiction="Fixture",
        source_type="original",
        intent="original",
        **updates,
    )


async def test_metadata_receipts_do_not_consume_usable_source_allowance(controller):
    c = controller
    c.config.max_sources = 1
    await c.acquire("https://metadata.example.org/document", "Unparsed metadata fixture")
    metadata = c.documents[digest("https://metadata.example.org/document")]
    assert metadata.status == "inaccessible" and not metadata.passage_ids
    assert not await c.usable_sources()
    await c.acquire("https://fixture.example.org/first", "Retained permitted fixture")
    assert len(await c.usable_sources()) == 1
    assert len(c.engine.acquisition_retriever.calls) == 2
    await c.acquire("https://fixture.example.org/second", "Deferred source beyond allowance")
    assert len(c.engine.acquisition_retriever.calls) == 2
    assert any("Usable external-source ceiling" in gap for gap in c.limit_gaps)


async def test_fetch_attempt_ceiling_remains_independent_of_usable_sources(controller):
    c = controller
    c.config.max_fetch_attempts = 1
    await c.acquire("https://metadata.example.org/document", "Metadata fixture")
    await c.acquire("https://fixture.example.org/deferred", "Still not fetched")
    assert not await c.usable_sources()
    assert len(c.engine.acquisition_retriever.calls) == 1
    assert any("Fetch-attempt ceiling" in gap for gap in c.limit_gaps)


async def test_search_preferences_reflect_processing_policy_without_restricting_discovery(
    controller,
):
    c = controller
    c.config.scope.preferred_domains = ["metadata.example.org", "fixture.example.org"]
    q = query(preferred_domains=["metadata.example.org", "fixture.example.org"])
    await c.search(q)
    effective_query, effective_config = c.engine.search_client.calls[-1]
    assert effective_query.preferred_domains == ["fixture.example.org"]
    assert effective_query.restricted_domains == []
    assert effective_config.scope.preferred_domains == ["fixture.example.org"]
    assert q.preferred_domains == ["metadata.example.org", "fixture.example.org"]
    policy = c.source_policy()
    assert policy["metadata_only_domains"] == ["metadata.example.org"]
    assert policy["access_denied_domains"] == ["denied.example.org"]
    assert policy["usable_original_domains"] == ["fixture.example.org"]
    with pytest.raises(PermissionError, match="restricted entirely"):
        c.validate_query(query(restricted_domains=["denied.example.org"]))


async def test_resume_reads_receipts_without_fetching_unacquired_search_results(controller):
    c = controller
    c.engine.search_client.results = [
        SearchResult(
            url="https://fixture.example.org/not-yet-acquired", title="Unacquired original"
        )
    ]
    await c.search(query())
    resumed = EvidenceAcquisition(c.engine, c.project_id, c.run_id, c.task_id)
    resumed.requirements = dict(c.requirements)
    await resumed.restore()
    assert len(resumed.queries) == 1 and not resumed.documents
    assert not c.engine.acquisition_retriever.calls
    await resumed.search(query())
    assert len(c.engine.search_client.calls) == 1  # Durable cached operation reused.


async def test_snapshot_requires_same_canonical_protocol_and_configuration(controller):
    c = controller
    payload = {
        "project_config": {},
        "config_hash": c.config_hash,
        "scope": c.config.scope.model_dump(),
        "brief": {"question": "Fixture", "completion_criteria": "Fixture completion"},
    }
    with pytest.raises(ValueError, match="legacy tooling"):
        c.apply_inputs(InvestigationInput(payload=payload))
    payload["controller_protocol"] = PROTOCOL
    c.apply_inputs(InvestigationInput(payload=payload))
    payload["config_hash"] = "different-frozen-configuration"
    with pytest.raises(ValueError, match="unchanged frozen"):
        c.apply_inputs(InvestigationInput(payload=payload))


async def test_search_stage_exhaustion_still_processes_acquired_sources(controller, monkeypatch):
    c = controller
    c.engine.search_client.results = [
        SearchResult(url="https://fixture.example.org/original", title="Permitted original")
    ]
    c.engine.search_client.fail_after = 1
    calls = []
    q1, q2 = query(), query().model_copy(update={"query": "Another current original fixture law"})

    async def assess(controller, pc, **kwargs):
        calls.append("coverage")
        return {
            "complete": False,
            "requirements": [
                {
                    "requirement_id": key,
                    "state": "unresolved",
                    "satisfied": False,
                    "provisional_answer": "SIMULATED unresolved answer",
                    "gaps": [],
                }
                for key in controller.requirements
            ],
            "question_gaps": [],
            "followup_queries": [q1.model_dump(mode="json"), q2.model_dump(mode="json")],
            "gaps": [],
            "stop_reason": "requirements_unresolved",
        }

    async def extract(controller, **kwargs):
        calls.append("extract")
        assert kwargs["source_document_ids"]
        return {"pending_available": 0}

    async def verify(controller, **kwargs):
        calls.append("verify")
        return {"remaining_selected_links": 0}

    async def report(controller, coverage, **kwargs):
        return "SIMULATED report: " + ", ".join(controller.requirements)

    async def critic(controller, coverage, **kwargs):
        return {"status": "deferred", "gaps": [], "reviews": []}

    monkeypatch.setattr(acquisition.answers, "assess_questions", assess)
    monkeypatch.setattr(acquisition.answers, "render_answer_report", report)
    monkeypatch.setattr(acquisition.answers, "review_material_conclusions", critic)
    monkeypatch.setattr(acquisition.evidence, "extract", extract)
    monkeypatch.setattr(acquisition.evidence, "verify", verify)
    brief = {
        "question": "Fixture investigation",
        "completion_criteria": "Fixture coverage",
        "evidence_requirements": ["Original fixture requirement"],
    }
    outcome = await c.run(brief, [], ProjectResearchConfig())
    assert calls[:4] == ["coverage", "extract", "verify", "coverage"]
    assert any(
        d["stage"] == "acquisition" and d["error_type"] == "StageBudgetExhausted"
        for d in outcome.coverage["deferred_stages"]
    )
    assert not outcome.technical_failure and not outcome.complete
    assert "req-1" in outcome.result.report and "completion" in outcome.result.report


async def test_rejected_url_remains_blocked_and_does_not_break_receipt_resume(controller):
    c = controller
    blocked = "file:///must-never-be-fetched"
    await c.acquire(blocked, "Rejected URL fixture")
    receipt = c.documents[digest(blocked)]
    assert receipt.status == "rejected" and receipt.reason
    assert not c.engine.acquisition_retriever.calls
    resumed = EvidenceAcquisition(c.engine, c.project_id, c.run_id, c.task_id)
    resumed.requirements = dict(c.requirements)
    await resumed.restore()
    assert resumed.documents[digest(blocked)] == receipt
    assert not c.engine.acquisition_retriever.calls


async def test_unallocated_optional_criticism_skips_adapter_and_credentials(
    controller, monkeypatch
):
    from research_engine.acquisition_resources_config import ResearchStagePolicy

    c = controller
    policy = ResearchStagePolicy(enabled=True)
    policy.stages["criticism"].max_model_calls = 0
    c.config.question_driven = policy

    async def assess(controller, pc, **kwargs):
        return {
            "complete": True,
            "requirements": [
                {
                    "requirement_id": key,
                    "state": "supported",
                    "satisfied": True,
                    "provisional_answer": "SIMULATED supported fixture answer",
                    "gaps": [],
                }
                for key in controller.requirements
            ],
            "question_gaps": [],
            "gaps": [],
            "stop_reason": "coverage_satisfied",
        }

    async def report(controller, coverage, **kwargs):
        return "SIMULATED complete answers: " + ", ".join(controller.requirements)

    async def critic(*args, **kwargs):
        raise AssertionError(
            "Unallocated optional critic must not reach profile or credential lookup"
        )

    monkeypatch.setattr(acquisition.answers, "assess_questions", assess)
    monkeypatch.setattr(acquisition.answers, "render_answer_report", report)
    monkeypatch.setattr(acquisition.answers, "review_material_conclusions", critic)
    brief = {
        "question": "Fixture investigation",
        "completion_criteria": "Fixture coverage",
        "evidence_requirements": ["Original fixture requirement"],
    }
    outcome = await c.run(brief, [], ProjectResearchConfig())
    assert outcome.complete and not outcome.technical_failure
    assert any(item["stage"] == "criticism" for item in outcome.coverage["deferred_stages"])
    assert not c.engine.search_client.calls


async def test_cached_query_from_other_project_is_not_reused(controller, database):
    from research_engine.db.models import ResearchProject

    c = controller
    q = query()
    c.config.search_cache_seconds = 600
    async with database.transaction() as session:
        other = ResearchProject(name="Other test project", description="Fixture cache")
        session.add(other)
        await session.flush()
        run = ResearchRun(project_id=other.id, config_hash="test", settings={})
        session.add(run)
        await session.flush()
        row = AgentExecution(
            project_id=other.id,
            run_id=run.id,
            agent="acquisition_search",
            status="completed",
            operation_key="fixture-cache",
            provenance={"cache_key": c.search_key(q)},
            output={
                "results": [
                    {"url": "https://fixture.example.org/private", "title": "Foreign project"}
                ]
            },
        )
        session.add(row)
        await session.flush()
    try:
        page = await c.search(q)
        assert (
            len(c.engine.search_client.calls) == 1
            and not page.results
            and not page.cached_from_execution
        )
    finally:
        async with database.transaction() as session:
            await session.delete(await session.get(AgentExecution, row.id))
            await session.flush()
            await session.delete(await session.get(ResearchRun, run.id))
            await session.flush()
            await session.delete(await session.get(ResearchProject, other.id))
