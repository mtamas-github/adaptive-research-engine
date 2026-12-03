"""Native continuation preparation in an isolated database; no provider execution."""

from __future__ import annotations

import hashlib
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from research_engine.acquisition_config import SourcePermission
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
from research_engine.services.tasks import TaskRepository
from research_engine.workflow.engine import Engine


@pytest.fixture
async def continuation(database, project, settings, config):
    config.workflow.research_only = True
    config.limits.max_cost = config.limits.task_cost = 1
    config.limits.max_tasks = config.limits.max_waves = 1
    config.limits.max_seconds = 1800
    config.research.timeout = 1200
    config.acquisition.question_driven = ResearchStagePolicy(enabled=True)
    config.acquisition.permissions = [
        SourcePermission(
            domain="original.example.org",
            full_document=True,
            authority="primary",
            permission_basis="Authored offline fixture; public reuse granted by test author",
        )
    ]
    engine = Engine(database, settings, config, SimpleNamespace())
    async with database.transaction() as session:
        task, _ = await TaskRepository(session, project.id).add(
            "Identify fictional fixture coverage"
        )
        task.status, task.attempt_count = "blocked", 1
        run = ResearchRun(
            project_id=project.id,
            status="review",
            mode="live",
            config_hash=config.fingerprint(),
            settings=config_snapshot(config),
            wave=1,
            active_seconds=200,
            provenance={
                "execution_protocol": "canonical-v1",
                "project_config": ProjectResearchConfig().model_dump(mode="json"),
            },
        )
        session.add(run)
        await session.flush()
        task.provenance = {
            "run_id": str(run.id),
            "evidence_requirements": ["Fictional fixture coverage"],
        }
        session.add(
            AgentExecution(
                project_id=project.id,
                run_id=run.id,
                task_id=task.id,
                agent="acquisition_snapshot",
                operation_key=f"{task.id}:acquisition:inputs",
                status="completed",
                output={"payload": {"controller_protocol": "canonical-v1"}},
                provider="local",
            )
        )
        source = Source(
            project_id=project.id,
            original_url="https://original.example.org/statistics",
            canonical_url="https://original.example.org/statistics",
            retrieval_status="retrieved",
        )
        session.add(source)
        await session.flush()
        content = "OFFLINE FICTIONAL FIXTURE: original coverage is explicitly limited to two annual observations."
        hash_ = hashlib.sha256(content.encode()).hexdigest()
        document = AcquisitionDocument(
            project_id=project.id,
            source_id=source.id,
            raw_content_hash=hash_,
            text_hash=hash_,
            policy_hash="a" * 64,
            byte_size=len(content),
            provenance={"permission": config.acquisition.permissions[0].model_dump(mode="json")},
        )
        session.add(document)
        await session.flush()
        passage = SourcePassage(
            project_id=project.id,
            source_id=source.id,
            acquisition_document_id=document.id,
            content_hash=hash_,
            text=content,
            locator="retained fixture",
            start_offset=0,
            end_offset=len(content),
        )
        session.add(passage)
        claim = Claim(
            project_id=project.id,
            task_id=task.id,
            text="Fictional fixture coverage",
            status="supported",
        )
        session.add(claim)
        await session.flush()
        evidence = Evidence(
            project_id=project.id,
            source_id=source.id,
            passage_id=passage.id,
            claim_id=claim.id,
            locator="fixture",
            excerpt=content,
            verification_status="verified",
        )
        session.add(evidence)
        review = HumanReview(
            project_id=project.id,
            run_id=run.id,
            review_key=f"research-only:{task.id}",
            reason="Incomplete coverage",
            context={"task_id": str(task.id), "research_only": True},
            status="pending",
        )
        session.add(review)
        for scope, identifier in (("project", project.id), ("run", run.id), ("task", task.id)):
            session.add(
                ResearchBudget(
                    project_id=project.id,
                    scope=scope,
                    scope_id=identifier,
                    limit=Decimal("1"),
                    spent=Decimal(".236896"),
                    reserved=0,
                )
            )
        session.add(
            UsageRecord(
                project_id=project.id,
                run_id=run.id,
                task_id=task.id,
                operation_key="historical-attempt",
                provider="synthetic",
                cost=Decimal(".236896"),
                cost_kind="estimated",
                details={"historical": True},
            )
        )
        await session.flush()
        values = SimpleNamespace(
            run_id=run.id,
            source_id=task.id,
            passage_id=passage.id,
            evidence_id=evidence.id,
            review_id=review.id,
            engine=engine,
        )
    revised = config.model_copy(deep=True)
    revised.execution_profile = "offline-targeted-continuation"
    revised.limits.max_tasks = revised.limits.max_waves = 2
    revised.limits.max_seconds, revised.research.timeout = 2700, 2400
    revised.acquisition.max_model_calls += 6
    revised.acquisition.question_driven.stages["extraction"].max_model_calls += 3
    engine.config = revised
    values.kwargs = {
        "passage_ids": [values.passage_id],
        "context_passage_ids": [],
        "existing_evidence_ids": [values.evidence_id],
        "allocation": Decimal(".70"),
        "note": "Authorised retained-only fictional continuation",
        "manifest_hash": "b" * 64,
    }
    return values


async def test_native_preparation_preserves_history_and_resolves_review_as_investigate(
    database, continuation
):
    c = continuation
    task = await c.engine.create_continuation(c.run_id, **c.kwargs)
    repeated = await c.engine.create_continuation(c.run_id, **c.kwargs)
    assert repeated.id == task.id
    async with database.transaction() as session:
        source = await session.get(ResearchTask, c.source_id)
        run = await session.get(ResearchRun, c.run_id)
        review = await session.get(HumanReview, c.review_id)
        assert source.status == "blocked" and source.attempt_count == 1
        assert source.provenance["superseded_by"] == str(task.id)
        assert task.status == "pending" and task.attempt_count == 0
        assert task.provenance["approved_allocation"] == "0.70"
        assert task.provenance["research_continuation"]["source_task_ids"] == [str(source.id)]
        assert run.wave == 1 and run.active_seconds == 200
        assert run.provenance["scope_task_ids"] == [str(task.id)]
        revision = run.provenance["resource_revisions"][0]
        assert revision["source_settings"]["limits"]["max_waves"] == 1
        assert revision["settings"]["limits"]["max_waves"] == 2
        assert review.status == "investigate"
        assert review.resolution["investigation_task_id"] == str(task.id)
        assert await session.scalar(select(func.count()).select_from(UsageRecord)) >= 1
        assert (
            await session.scalar(
                select(func.count())
                .select_from(ResearchTask)
                .where(ResearchTask.project_id == source.project_id)
            )
            == 2
        )
        budgets = list(
            await session.scalars(
                select(ResearchBudget).where(ResearchBudget.project_id == source.project_id)
            )
        )
        assert len(budgets) == 3 and all(
            b.reserved == 0 and b.spent == Decimal(".236896") for b in budgets
        )
        # Preparation does not execute or reserve another whole-dollar task.
        assert (
            await session.scalar(
                select(func.count())
                .select_from(AgentExecution)
                .where(AgentExecution.run_id == c.run_id)
            )
            == 1
        )


@pytest.mark.parametrize(
    "invalid", ["financial", "policy", "corrupt_passage", "unreceipted", "allocation"]
)
async def test_preparation_rejects_policy_finance_integrity_and_receipt_failures(
    database, continuation, invalid
):
    c = continuation
    if invalid == "financial":
        c.engine.config.limits.max_cost = 2
    elif invalid == "policy":
        c.engine.config.acquisition.permissions[0].access = False
    elif invalid == "allocation":
        c.kwargs["allocation"] = Decimal(".80")
    else:
        async with database.transaction() as session:
            if invalid == "corrupt_passage":
                passage = await session.get(SourcePassage, c.passage_id)
                passage.text += "CORRUPTED"
            else:
                session.add(
                    AgentExecution(
                        project_id=(await session.get(ResearchRun, c.run_id)).project_id,
                        run_id=c.run_id,
                        task_id=c.source_id,
                        agent="acquisition_extractor",
                        operation_key="unknown-dispatch",
                        status="failed",
                        provider="openai",
                        provenance={"failure": {"dispatched": True}},
                    )
                )
    with pytest.raises(ValueError):
        await c.engine.create_continuation(c.run_id, **c.kwargs)
    async with database.transaction() as session:
        source = await session.get(ResearchTask, c.source_id)
        assert not source.provenance.get("superseded_by")
        assert (await session.get(HumanReview, c.review_id)).status == "pending"


async def test_native_scheduler_reserves_remaining_allocation_without_replaying_source(
    database, continuation
):
    c = continuation
    # Recorded M2 cumulative clocks: another full 2400s does not fit, but the
    # remaining investigation allowance does. Neither clock may be reset.
    async with database.transaction() as session:
        run = await session.get(ResearchRun, c.run_id)
        run.active_seconds = 465.423940
        snapshot = await session.scalar(
            select(AgentExecution).where(AgentExecution.run_id == c.run_id)
        )
        snapshot.duration_seconds = 459.675946
    task = await c.engine.create_continuation(c.run_id, **c.kwargs)
    async with database.transaction() as session:
        run = await session.get(ResearchRun, c.run_id)
        run.status = "running"  # The normal graph gate performs this after investigate resolution.
        project_id = run.project_id
    result = await c.engine._schedule(
        {
            "project_id": str(project_id),
            "run_id": str(c.run_id),
            "selected": [],
            "route": "schedule",
        }
    )
    assert result == {"selected": [str(task.id)], "route": "execute"}
    async with database.transaction() as session:
        run = await session.get(ResearchRun, c.run_id)
        source = await session.get(ResearchTask, c.source_id)
        retry = await session.get(ResearchTask, task.id)
        assert run.wave == 2 and run.active_seconds == 465.423940
        assert source.attempt_count == 1 and retry.attempt_count == 1
        assert source.status == "blocked" and retry.status == "running"
        budgets = list(
            await session.scalars(
                select(ResearchBudget).where(ResearchBudget.project_id == project_id)
            )
        )
        assert all(b.reserved == Decimal(".70") for b in budgets if b.scope_id != source.id)
        assert next(b for b in budgets if b.scope_id == source.id).reserved == 0
        assert sum(b.spent for b in budgets if b.scope == "project") == Decimal(".236896")
        assert (
            await session.scalar(
                select(func.count())
                .select_from(AgentExecution)
                .where(AgentExecution.run_id == run.id)
            )
            == 1
        )


async def test_preparation_repeats_safely_after_review_transaction_interruption(
    database, continuation, monkeypatch
):
    from research_engine.services import reviews

    c = continuation
    native_resolve = reviews.resolve_review

    async def interrupted(*args, **kwargs):
        raise RuntimeError("OFFLINE simulated interruption before native review resolution")

    monkeypatch.setattr(reviews, "resolve_review", interrupted)
    with pytest.raises(RuntimeError, match="simulated interruption"):
        await c.engine.create_continuation(c.run_id, **c.kwargs)
    async with database.transaction() as session:
        run = await session.get(ResearchRun, c.run_id)
        prepared_id = run.provenance["resource_revisions"][0]["continuation_task_id"]
        assert (await session.get(HumanReview, c.review_id)).status == "pending"
    monkeypatch.setattr(reviews, "resolve_review", native_resolve)
    task = await c.engine.create_continuation(c.run_id, **c.kwargs)
    assert str(task.id) == prepared_id
    async with database.transaction() as session:
        assert (await session.get(HumanReview, c.review_id)).status == "investigate"
        run = await session.get(ResearchRun, c.run_id)
        assert len(run.provenance["resource_revisions"]) == 1
        assert (
            await session.scalar(
                select(func.count())
                .select_from(ResearchTask)
                .where(ResearchTask.project_id == run.project_id)
            )
            == 2
        )
