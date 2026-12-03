"""Report-only commands reserve and settle separately from completed research."""

from __future__ import annotations

import copy
import hashlib
import json
from decimal import Decimal
from types import SimpleNamespace as N

import httpx
import pytest
from sqlalchemy import select

from research_engine.acquisition_config import AcquisitionScope, SourcePermission
from research_engine.acquisition_resources_config import ResearchStagePolicy
from research_engine.config import config_snapshot
from research_engine.db.models import (
    AcquisitionDocument,
    AgentExecution,
    Claim,
    Evidence,
    HumanReview,
    ResearchBudget,
    ResearchRun,
    ResearchTask,
    Source,
    SourcePassage,
    UsageRecord,
)
from research_engine.project_config import ProjectResearchConfig
from research_engine.providers.openai import StructuredProvider
from research_engine.services.budgets import BudgetExhausted
from research_engine.services.reporting import project_snapshot, row_dict
from research_engine.services.tasks import TaskRepository
from research_engine.workflow.engine import Engine


@pytest.fixture
async def report_execution(database, project, settings, config, monkeypatch):
    config.workflow.research_only = True
    config.limits.max_cost = config.limits.task_cost = 1
    config.limits.max_seconds = 1800
    config.research.timeout = 1200
    config.acquisition.scope = AcquisitionScope(languages=["en"], jurisdictions=["Fixture"])
    config.acquisition.permissions = [
        SourcePermission(
            domain="fixture.example.org",
            full_document=True,
            authority="primary",
            permission_basis="Authored fictional fixture",
        )
    ]
    config.acquisition.question_driven = ResearchStagePolicy(enabled=True)
    config.acquisition.question_driven.stages["report"].max_model_calls = 1
    config.acquisition.question_driven.stages["report"].max_cost_usd = Decimal(".08")
    config.agents["acquisition_writer"] = config.acquisition.writer_profile = "fixture"
    config.models["fixture"].max_context_chars = 60000
    monkeypatch.setenv("OFFLINE_UNUSED", "not-a-live-key")
    calls = []

    def respond(request):
        body = json.loads(request.content)
        context = json.loads(body["messages"][-1]["content"].split("\n", 1)[1])
        calls.append(body)
        rows = context["claims"]
        value = {
            "sections": [
                {
                    "title": "Fictional source coverage",
                    "requirement_ids": ["req-1"],
                    "statements": [
                        {
                            "text": r["text"],
                            "evidence_ids": [e["id"] for e in r["evidence"]],
                            "classification": "verified_fact",
                            "qualifications": ["OFFLINE authored fixture only."],
                        }
                        for r in rows
                    ],
                }
            ],
        }
        return httpx.Response(
            200,
            request=request,
            json={
                "id": "offline-writer",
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

    engine = Engine(
        database,
        settings,
        config,
        StructuredProvider(config, settings.prompt_dir, transport=httpx.MockTransport(respond)),
    )
    pc = ProjectResearchConfig()
    brief = {
        "question": "OFFLINE fictional facts",
        "evidence_requirements": ["Establish fictional source coverage"],
        "completion_criteria": "Establish fictional source coverage",
    }
    async with database.transaction() as s:
        task, _ = await TaskRepository(s, project.id).add(
            brief["question"], completion_criteria=brief["completion_criteria"]
        )
        task.status, task.attempt_count = "blocked", 1
        coverage = {
            "complete": False,
            "stop_reason": "remaining_scope",
            "requirements": [
                {"requirement_id": "req-1", "state": "partial", "satisfied": False, "gaps": []}
            ],
        }
        run = ResearchRun(
            project_id=project.id,
            status="review",
            mode="live",
            config_hash=config.fingerprint(),
            settings=config_snapshot(config),
            active_seconds=200,
            wave=1,
            provenance={
                "execution_protocol": "canonical-v1",
                "project_config": pc.model_dump(mode="json"),
            },
        )
        s.add(run)
        await s.flush()
        task.provenance = {
            "run_id": str(run.id),
            "knowledge_committed": True,
            "reservation": "1",
            "acquisition_coverage": coverage,
        }
        source = Source(
            project_id=project.id,
            original_url="https://fixture.example.org/facts",
            canonical_url="https://fixture.example.org/facts",
            title="OFFLINE authored original",
            retrieval_status="retrieved",
        )
        s.add(source)
        await s.flush()
        raw = "OFFLINE fictional original supports two annual observations."
        h = hashlib.sha256(raw.encode()).hexdigest()
        doc = AcquisitionDocument(
            project_id=project.id,
            source_id=source.id,
            raw_content_hash=h,
            text_hash=h,
            policy_hash="a" * 64,
            byte_size=len(raw),
            provenance={
                "origin": "external",
                "permission": config.acquisition.permissions[0].model_dump(mode="json"),
            },
        )
        s.add(doc)
        await s.flush()
        passage = SourcePassage(
            project_id=project.id,
            source_id=source.id,
            acquisition_document_id=doc.id,
            content_hash=h,
            text=raw,
            locator="authored fixture",
            start_offset=0,
            end_offset=len(raw),
        )
        s.add(passage)
        claim = Claim(
            project_id=project.id,
            task_id=task.id,
            text=raw,
            kind="direct",
            status="supported",
            jurisdiction="Fixture",
            provenance={
                "requirement_ids": ["req-1"],
                "validated_applicable_jurisdictions": ["Fixture"],
            },
        )
        s.add(claim)
        await s.flush()
        evidence = Evidence(
            project_id=project.id,
            claim_id=claim.id,
            source_id=source.id,
            passage_id=passage.id,
            locator="authored fixture",
            excerpt=raw,
            verification_status="verified",
            provenance={"verification_processing": "completed", "verification": {"verified": True}},
        )
        s.add(evidence)
        snapshot = AgentExecution(
            project_id=project.id,
            run_id=run.id,
            task_id=task.id,
            agent="acquisition_snapshot",
            operation_key=f"{task.id}:acquisition:inputs",
            status="completed",
            provider="local",
            output={
                "payload": {
                    "brief": brief,
                    "scope": config.acquisition.scope.model_dump(mode="json"),
                    "project_config": pc.model_dump(mode="json"),
                    "controller_protocol": "canonical-v1",
                    "config_hash": config.fingerprint(),
                }
            },
            provenance={"actual_cost": 0, "usage_complete": True},
        )
        s.add(snapshot)
        review = HumanReview(
            project_id=project.id,
            run_id=run.id,
            review_key="factual-fixture",
            reason="Incomplete factual coverage",
            status="pending",
            context={"task_id": str(task.id), "research_only": True},
        )
        s.add(review)
        await s.flush()
        historical = UsageRecord(
            project_id=project.id,
            run_id=run.id,
            task_id=task.id,
            operation_key=f"{task.id}:attempt:1",
            provider="offline-historical",
            cost=Decimal(".1"),
            cost_kind="estimated",
            details={"usage_complete": True, "charged_operation_keys": [f"{snapshot.id}:retry:0"]},
        )
        s.add(historical)
        for scope, sid in (("project", project.id), ("run", run.id), ("task", task.id)):
            s.add(
                ResearchBudget(
                    project_id=project.id,
                    scope=scope,
                    scope_id=sid,
                    limit=1,
                    spent=Decimal(".1"),
                    reserved=0,
                )
            )
        await s.flush()
        return N(
            engine=engine,
            project_id=project.id,
            run_id=run.id,
            task_id=task.id,
            review_id=review.id,
            historical_id=historical.id,
            calls=calls,
            kwargs={
                "writer_profile": "fixture",
                "allocation": Decimal(".08"),
                "max_output_tokens": 4096,
            },
        )


async def test_prepare_is_unpaid_and_keeps_original_research_configuration(
    database, report_execution
):
    f = report_execution
    before = await project_snapshot(database, f.project_id)
    manifest = await f.engine.synthesize_only(f.run_id, f.task_id, **f.kwargs)
    assert not manifest["blockers"] and manifest["required_model_calls"] == 1 and not f.calls
    assert manifest["requests"][0]["model"] == "fictional-offline"
    assert manifest["model_profile"]["max_output_tokens"] == 4096
    assert manifest["context_chars"][0] < 60000
    assert await project_snapshot(database, f.project_id) == before
    with pytest.raises(ValueError, match="exact current proposal hash"):
        await f.engine.synthesize_only(
            f.run_id, f.task_id, **f.kwargs, allow_paid=True, proposal_hash="wrong"
        )
    assert await project_snapshot(database, f.project_id) == before


async def test_paid_boundary_uses_unique_settlement_and_preserves_review_and_history(
    database, report_execution
):
    f = report_execution
    manifest = await f.engine.synthesize_only(f.run_id, f.task_id, **f.kwargs)
    async with database.transaction() as s:
        oldusage = row_dict(await s.get(UsageRecord, f.historical_id))
        oldtask = row_dict(await s.get(ResearchTask, f.task_id))
        run = await s.get(ResearchRun, f.run_id)
        settings = copy.deepcopy(run.settings)
        config_hash = run.config_hash
    result = await f.engine.synthesize_only(
        f.run_id, f.task_id, **f.kwargs, allow_paid=True, proposal_hash=manifest["proposal_hash"]
    )
    assert len(f.calls) == 1 and f.calls[0]["model"] == "fictional-offline"
    assert f.calls[0]["max_completion_tokens"] == 4096
    assert result["result"]["synthesis_status"] == "consolidated"
    duplicate = await f.engine.synthesize_only(
        f.run_id, f.task_id, **f.kwargs, allow_paid=True, proposal_hash=manifest["proposal_hash"]
    )
    assert duplicate["already_settled"] and len(f.calls) == 1
    async with database.transaction() as s:
        assert row_dict(await s.get(UsageRecord, f.historical_id)) == oldusage
        assert row_dict(await s.get(ResearchTask, f.task_id)) == oldtask
        run = await s.get(ResearchRun, f.run_id)
        assert (
            run.settings == settings
            and run.config_hash == config_hash
            and run.status == "review"
            and run.wave == 1
        )
        review = await s.get(HumanReview, f.review_id)
        assert review.status == "pending" and not review.resolution
        rows = list(await s.scalars(select(UsageRecord).where(UsageRecord.run_id == f.run_id)))
        assert len(rows) == 2
        report = [r for r in rows if r.id != f.historical_id][0]
        assert report.operation_key == manifest["operation_key"] and report.cost == Decimal(
            ".000060"
        )
        budgets = list(
            await s.scalars(
                select(ResearchBudget).where(ResearchBudget.project_id == run.project_id)
            )
        )
        assert all(b.spent == Decimal(".100060") and b.reserved == 0 for b in budgets)
        operations = list(
            await s.scalars(select(AgentExecution).where(AgentExecution.task_id == f.task_id))
        )
        assert {o.agent for o in operations} == {"acquisition_snapshot", "acquisition_writer"}


async def test_report_budget_proposal_is_explicit_and_never_raises_project_ceiling(
    database, report_execution
):
    f = report_execution
    too_small = {**f.kwargs, "allocation": Decimal(".000001")}
    manifest = await f.engine.synthesize_only(f.run_id, f.task_id, **too_small)
    assert "Packed requests exceed" in "; ".join(manifest["blockers"])
    with pytest.raises(BudgetExhausted):
        await f.engine.synthesize_only(
            f.run_id,
            f.task_id,
            **too_small,
            allow_paid=True,
            proposal_hash=manifest["proposal_hash"],
        )
    revised = await f.engine.synthesize_only(
        f.run_id, f.task_id, **f.kwargs, report_cost_limit=Decimal(".10")
    )
    assert (
        revised["report_stage_limit_usd"] == "0.10"
        and revised["previous_report_stage_limit_usd"] == "0.08"
    )
    async with database.transaction() as s:
        run = await s.get(ResearchRun, f.run_id)
        assert (
            run.settings["acquisition"]["question_driven"]["stages"]["report"]["max_cost_usd"]
            == "0.08"
        )
    with pytest.raises(ValueError, match="unchanged financial ceiling"):
        await f.engine.synthesize_only(
            f.run_id, f.task_id, **f.kwargs, report_cost_limit=Decimal("2")
        )
    assert not f.calls


async def test_completed_report_receipt_recovery_does_not_reserve_or_dispatch_twice(
    database, report_execution, monkeypatch
):
    f = report_execution
    proposal = await f.engine.synthesize_only(f.run_id, f.task_id, **f.kwargs)
    original_settle = f.engine._settle

    async def interrupted(*args, **kwargs):
        raise RuntimeError("SIMULATED process interruption before report settlement")

    monkeypatch.setattr(f.engine, "_settle", interrupted)
    with pytest.raises(RuntimeError, match="SIMULATED process interruption"):
        await f.engine.synthesize_only(
            f.run_id,
            f.task_id,
            **f.kwargs,
            allow_paid=True,
            proposal_hash=proposal["proposal_hash"],
        )
    assert len(f.calls) == 1
    async with database.transaction() as s:
        budgets = list(
            await s.scalars(select(ResearchBudget).where(ResearchBudget.project_id == f.project_id))
        )
        assert all(b.reserved == Decimal(".08") for b in budgets)
    monkeypatch.setattr(f.engine, "_settle", original_settle)
    recovered = await f.engine.synthesize_only(
        f.run_id,
        f.task_id,
        **f.kwargs,
        allow_paid=True,
        proposal_hash=proposal["proposal_hash"],
    )
    assert recovered["paid_calls"] == 0 and len(f.calls) == 1
    async with database.transaction() as s:
        usages = list(await s.scalars(select(UsageRecord).where(UsageRecord.run_id == f.run_id)))
        assert len(usages) == 2
        budgets = list(
            await s.scalars(select(ResearchBudget).where(ResearchBudget.project_id == f.project_id))
        )
        assert all(b.reserved == 0 and b.spent == Decimal(".100060") for b in budgets)
