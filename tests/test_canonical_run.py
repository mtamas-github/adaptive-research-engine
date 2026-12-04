"""One real native run and checkpoint resume with fictional boundary responses.

The only substituted components are model/search HTTP transports and document
retrieval. All processing, verification, persistence, review, documentation and
settlement run through the production implementation in an isolated database.
"""

from __future__ import annotations

import copy
import json
from collections import Counter
from decimal import Decimal
from types import SimpleNamespace as N

import httpx
import pytest
from sqlalchemy import select

from research_engine.acquisition_config import AcquisitionScope, SourcePermission
from research_engine.acquisition_resources_config import ResearchStagePolicy
from research_engine.config import Configuration, ModelProfile
from research_engine.db.models import (
    AgentExecution,
    Artifact,
    Claim,
    DocumentRevision,
    Evidence,
    HumanReview,
    ResearchBudget,
    ResearchRun,
    UsageRecord,
)
from research_engine.providers.openai import StructuredProvider
from research_engine.services.reviews import resolve_review
from research_engine.services.search import TavilySearchClient
from research_engine.services.tasks import TaskRepository
from research_engine.workflow.engine import Engine


@pytest.mark.parametrize("provided_known", [False, True])
async def test_fictional_native_run_report_settlement_and_ordinary_checkpoint_resume(
    database, project, settings, monkeypatch, provided_known
):
    url = "https://fixture.example.org/lumen-original"
    config = Configuration()
    config.workflow.research_only = True
    config.limits.max_waves = 1
    config.limits.max_seconds = 180
    config.research.timeout = 5
    config.acquisition.scope = AcquisitionScope(languages=["en"], jurisdictions=["Fixture"])
    config.acquisition.permissions = [
        SourcePermission(
            domain="fixture.example.org",
            full_document=True,
            authority="primary",
            independence_group="owned-fictional-original",
            permission_basis="Authored exclusively for the isolated offline test; no agricultural assertions",
        )
    ]
    config.models = {
        "fixture": ModelProfile(
            provider="openai",
            model="offline-canonical-fixture",
            api_key_env="ARE_CANONICAL_TEST_KEY",
            max_context_chars=60000,
            max_output_tokens=4096,
            timeout=1,
            retries=0,
            input_per_million=0.1,
            output_per_million=0.5,
        )
    }
    config.agents = {
        role: "fixture" for role in ["acquisition_coverage", "acquisition_extractor", "verifier"]
    }
    config.acquisition.coverage_profile = config.acquisition.extractor_profile = "fixture"
    policy = ResearchStagePolicy(enabled=True)
    policy.stages["criticism"].max_model_calls = 0
    if provided_known:
        config.research.source_urls = [url]
        policy.stages["acquisition"].max_search_calls = 0
    config.acquisition.question_driven = policy
    monkeypatch.setenv("ARE_CANONICAL_TEST_KEY", "offline-not-a-live-key")
    monkeypatch.setenv(config.search.api_key_env, "offline-not-a-live-search-key")
    model_calls, search_calls, fetches = [], [], []
    sequence = []

    def model_response(request):
        body = json.loads(request.content)
        name = body["response_format"]["json_schema"]["name"]
        context = json.loads(body["messages"][-1]["content"].split("\n", 1)[1])
        model_calls.append(name)
        sequence.append("model:" + name)
        if name == "QuestionAssessment":
            links = [
                e["id"]
                for row in context["support"]
                for e in row["evidence"]
                if e["stance"] == "supporting"
            ]
            key = context["requirement_id"]
            value = {
                "requirement_id": key,
                "state": "partial" if links else "unresolved",
                "provisional_answer": "OFFLINE FICTIONAL FIXTURE: Lumen's original states a calibration interval of 12 fixture days."
                if links
                else "OFFLINE FICTIONAL FIXTURE: the original calibration interval has not been acquired.",
                "supporting_evidence_ids": links,
                "gaps": [
                    {
                        "key": "independent-original" if links else "original-needed",
                        "text": "A second independent original is absent; the existing two-source policy remains in force."
                        if links
                        else "Acquire the permitted authored fictional original.",
                        "human_only": False,
                    }
                ],
                "followup_queries": []
                if links
                else [
                    {
                        "query": "Lumen fictional calibration interval original contrary evidence",
                        "requirement_ids": [key],
                        "language": "en",
                        "jurisdiction": "Fixture",
                        "source_type": "owned fictional original",
                        "intent": "disconfirm",
                        "preferred_domains": ["fixture.example.org"],
                        "restricted_domains": [],
                    }
                ],
                "additional_research_justified": not bool(links),
            }
        elif name == "ExtractionChoices":
            rows = context["passages"]
            value = {
                "claims": [
                    {
                        "text": "OFFLINE FICTIONAL FIXTURE: Lumen's calibration interval is 12 fixture days.",
                        "kind": "direct",
                        "requirement_ids": list(context["requirements"]),
                        "applicable_jurisdictions": ["Fixture"],
                        "legal_origin": None,
                        "time_period": "Fictional test period",
                        "units": "fixture days",
                        "denominator": None,
                        "references": [
                            {"passage_id": rows[0]["passage_id"], "stance": "supporting"}
                        ],
                    }
                ],
                "passages": [
                    {
                        "passage_id": p["passage_id"],
                        "languages": ["en"],
                        "material": True,
                        "status": "complete",
                        "rationale": "Authored fictional fixture only",
                    }
                    for p in rows
                ],
                "overflow": False,
                "unresolved_questions": [],
            }
        elif name == "VerificationChoices":
            value = {
                "verdicts": [
                    {
                        "evidence_id": e["evidence_id"],
                        "supported": True,
                        "jurisdiction_matches": True,
                        "scope_matches": True,
                        "time_matches": True,
                        "original_source": True,
                        "rationale": "OFFLINE FICTIONAL FIXTURE: exact retained authored source supports this artificial statement only.",
                        "applicable_jurisdictions": ["Fixture"],
                    }
                    for e in context["evidence"]
                ]
            }
        else:
            raise AssertionError("Unexpected provider operation: " + name)
        return httpx.Response(
            200,
            request=request,
            headers={"x-request-id": f"offline-model-{len(model_calls)}"},
            json={
                "id": f"offline-completion-{len(model_calls)}",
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
                "usage": {"prompt_tokens": 100, "completion_tokens": 100, "total_tokens": 200},
            },
        )

    def search_response(request):
        search_calls.append(json.loads(request.content))
        return httpx.Response(
            200,
            request=request,
            json={
                "request_id": f"offline-search-{len(search_calls)}",
                "usage": {"credits": 2},
                "results": [
                    {
                        "url": url,
                        "title": "Owned fictional Lumen original",
                        "content": "Offline authored fixture; not an agricultural fact",
                        "score": 1.0,
                    }
                ],
            },
        )

    class Retrieval:
        async def retrieve_document(self, target):
            fetches.append(target)
            sequence.append("fetch")
            return N(
                content=b"OFFLINE FICTIONAL FIXTURE ONLY. In the fictional Lumen observatory in Fixture, the calibration interval is 12 fixture days. This original was authored exclusively for an offline software test and makes no agricultural or real-world assertion.",
                final_url=target,
                redirects=[],
                license_urls=[],
                media_type="text/plain",
            )

    def engine_instance():
        provider = StructuredProvider(
            config, settings.prompt_dir, transport=httpx.MockTransport(model_response)
        )
        engine = Engine(database, settings, config, provider)
        engine.search_client = TavilySearchClient(
            config.search.api_key_env, transport=httpx.MockTransport(search_response)
        )
        engine.acquisition_retriever = Retrieval()
        return engine

    async with database.transaction() as session:
        task, _ = await TaskRepository(session, project.id).add(
            "OFFLINE FICTIONAL FIXTURE: establish Lumen's calibration interval",
            completion_criteria="Establish the fictional calibration interval from retained original evidence or disclose the exact gap",
        )
    first = engine_instance()
    run = await first.create_run(project.id)
    initial = await first.invoke(run.id)
    assert initial.get("__interrupt__")  # Ordinary durable human gate after report/settlement.
    async with database.transaction() as session:
        completed = list(
            await session.scalars(select(AgentExecution).where(AgentExecution.run_id == run.id))
        )
        before = {
            e.id: {
                "output": copy.deepcopy(e.output),
                "provenance": copy.deepcopy(e.provenance),
                "retry_count": e.retry_count,
                "updated_at": e.updated_at,
                "status": e.status,
                "error": e.error,
            }
            for e in completed
        }
        evidence = list(
            await session.scalars(
                select(Evidence)
                .join(Claim, Evidence.claim_id == Claim.id)
                .where(Claim.task_id == task.id)
            )
        )
        assert len(evidence) == 1 and evidence[0].verification_status == "verified"
        outcomes = list(
            await session.scalars(
                select(Artifact).where(
                    Artifact.run_id == run.id, Artifact.kind == "factual_research_synthesis"
                )
            )
        )
        reviews = list(
            await session.scalars(
                select(HumanReview).where(
                    HumanReview.run_id == run.id, HumanReview.status == "pending"
                )
            )
        )
        revisions = list(
            await session.scalars(
                select(DocumentRevision).where(DocumentRevision.project_id == project.id)
            )
        )
        usages = list(
            await session.scalars(select(UsageRecord).where(UsageRecord.run_id == run.id))
        )
        budgets = list(
            await session.scalars(
                select(ResearchBudget).where(ResearchBudget.project_id == project.id)
            )
        )
    assert outcomes and revisions and usages and reviews
    report = json.loads(
        first.artifacts.read(project.id, outcomes[-1].location, outcomes[-1].content_hash)
    )["report"]
    assert "Lumen" in report and url in report and "PARTIAL" in report.upper()
    assert len(search_calls) == (0 if provided_known else 1)
    assert len(fetches) == 1
    before_fetch = sequence[: sequence.index("fetch")]
    assert before_fetch == ([] if provided_known else ["model:QuestionAssessment"])
    if provided_known:
        assert sequence[:3] == ["fetch", "model:ExtractionChoices", "model:VerificationChoices"]
    assert (
        Counter(model_calls)["ExtractionChoices"]
        == Counter(model_calls)["VerificationChoices"]
        == 1
    )
    assert all(b.reserved == Decimal(0) for b in budgets)
    assert any("independent" in report.lower() for _ in [0])
    counts = (Counter(model_calls), len(search_calls), len(fetches))
    for review in reviews:
        assert review.context.get("research_only") and not review.context.get("proposed_actions")
        await resolve_review(
            database,
            review.id,
            "approved",
            note="Isolated fictional factual-review acknowledgement only; no business decision exists",
            actor="offline-test",
        )
    resumed = engine_instance()
    await resumed.invoke(run.id, resume=True)
    assert counts == (Counter(model_calls), len(search_calls), len(fetches))
    async with database.transaction() as session:
        after = list(
            await session.scalars(select(AgentExecution).where(AgentExecution.run_id == run.id))
        )
        assert {
            e.id: {
                "output": e.output,
                "provenance": e.provenance,
                "retry_count": e.retry_count,
                "updated_at": e.updated_at,
                "status": e.status,
                "error": e.error,
            }
            for e in after
        } == before
        old = ResearchRun(
            project_id=project.id,
            mode="live",
            status="created",
            config_hash=config.fingerprint(),
            settings=config.model_dump(mode="json"),
            provenance={},
        )
        session.add(old)
        await session.flush()
        historical_id = old.id
    with pytest.raises(ValueError, match="[Hh]istorical|canonical"):
        await resumed.invoke(historical_id, resume=True)
    assert counts == (Counter(model_calls), len(search_calls), len(fetches))
