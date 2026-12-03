from __future__ import annotations

import asyncio
import copy
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import select

from research_engine.agents.schemas import Extraction, Verification
from research_engine.db.models import (
    AgentExecution,
    Claim,
    Evidence,
)
from research_engine.services.knowledge import persist_extraction, persist_source
from research_engine.services.processing_recovery import inspect_processing, recover_processing
from research_engine.services.reporting import project_snapshot
from research_engine.services.retrieval import SafeRetriever, UnsafeURL
from research_engine.services.tasks import TaskRepository
from research_engine.workers.base import RetrievedSource
from research_engine.workers.synthetic import SyntheticAgents, SyntheticWorker
from research_engine.workflow.engine import Engine


class MixedAgents(SyntheticAgents):
    async def generate(self, role, context, schema):
        result, meta = await super().generate(role, context, schema)
        if schema is Extraction:
            good = result.claims[0].model_dump()
            bad = copy.deepcopy(good)
            bad["text"] = "Unsupported claim with no destination"
            bad["evidence"][0]["source_url"] = ""
            later = copy.deepcopy(good)
            later["text"] = "An eligible claim after a rejected reference"
            result = Extraction(
                claims=[good, bad, later],
                assumptions=[],
                risks=[],
                opportunities=[],
                unresolved_questions=[],
            )
        return result, meta


async def test_actual_task_pipeline_continues_after_rejected_reference(
    database, project, settings, config
):
    config.limits.max_waves = 1

    class MixedWorker(SyntheticWorker):
        async def research(self, request):
            result = await super().research(request)
            result.sources.extend(
                RetrievedSource(url=url, content="Untrusted")
                for url in ["", "http://127.0.0.1/private", "file:///etc/passwd"]
            )
            return result

    engine = Engine(database, settings, config, MixedWorker(), MixedAgents())
    async with database.transaction() as session:
        task, _ = await TaskRepository(session, project.id).add("Mixed source security processing")
    run = await engine.create_run(project.id, mode="synthetic")
    await engine.invoke(run.id)
    data = await project_snapshot(database, project.id)
    assert next(t for t in data["tasks"] if t["id"] == str(task.id))["status"] == "completed"
    statuses = {c["text"]: c["status"] for c in data["claims"]}
    assert statuses["Unsupported claim with no destination"] == "unsupported"
    assert statuses["An eligible claim after a rejected reference"] == "supported"
    assert list(statuses.values()).count("supported") == 2
    assert len(data["evidence"]) == 2 and all(
        e["verification_status"] == "verified" for e in data["evidence"]
    )
    assert [e["operation_key"] for e in data["execution_history"] if e["agent"] == "verifier"] == [
        f"{task.id}:verify:0:0",
        f"{task.id}:verify:2:0",
    ]
    rejected = [e for e in data["audit_events"] if e["event"] == "source_rejected"]
    assert rejected[0]["details"]["source_url"] == ""
    assert rejected[0]["details"]["reason"] == "Only credential-free HTTP(S) URLs are allowed"


@pytest.mark.parametrize(
    "url",
    ["", "http://127.0.0.1/private", "file:///etc/passwd", "https://name:secret@example.org/"],
)
async def test_rejected_reference_cannot_promote_claim_even_with_model_agreement(
    database, project, settings, config, url
):
    engine = Engine(database, settings, config, SyntheticWorker(), SyntheticAgents())
    async with database.transaction() as session:
        task, _ = await TaskRepository(session, project.id).add("Reject invalid evidence URL")
        source = await persist_source(
            session,
            project.id,
            RetrievedSource(url="https://example.org/valid"),
            b"Original",
            engine.documents,
        )
        payload = {
            "text": "Claim",
            "kind": "direct",
            "jurisdiction": None,
            "time_period": None,
            "units": None,
            "evidence": [
                {"source_url": url, "excerpt": "Original", "locator": "p1", "stance": "supporting"}
            ],
        }
        await persist_extraction(
            session,
            task,
            Extraction(
                claims=[payload],
                assumptions=[],
                risks=[],
                opportunities=[],
                unresolved_questions=[],
            ),
            {source.canonical_url: source},
            {"0:0": {"verified": True}},
        )
        claim = await session.scalar(select(Claim).where(Claim.task_id == task.id))
        assert claim.status == "unsupported" and claim.provenance["rejected_references"]
        assert not list(
            await session.scalars(select(Evidence).where(Evidence.claim_id == claim.id))
        )


async def test_redirect_to_private_host_stays_blocked(monkeypatch):
    import asyncio

    calls = []
    original_client = httpx.AsyncClient

    async def resolve(*args, **kwargs):
        return [(2, 1, 6, "", ("93.184.216.34", 443))]

    async def respond(request):
        calls.append(str(request.url))
        return httpx.Response(302, headers={"location": "http://127.0.0.1/private"})

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)
    monkeypatch.setattr(
        "research_engine.services.retrieval.httpx.AsyncClient",
        lambda **kw: original_client(transport=httpx.MockTransport(respond), **kw),
    )
    with pytest.raises(UnsafeURL, match="Nonpublic"):
        await SafeRetriever().retrieve("https://example.org/public")
    assert calls == ["https://93.184.216.34/public"]


async def seeded_failure(database, project, settings, config):
    # A persistence crash after the real worker/extractor/verifier receipt machinery.
    config.limits.task_cost = 10
    engine = Engine(database, settings, config, SyntheticWorker(), MixedAgents())
    config.limits.max_waves = 1
    async with database.transaction() as session:
        task, _ = await TaskRepository(session, project.id).add("Recover archived processing stage")
    run = await engine.create_run(project.id, mode="synthetic")
    return engine, task, run


async def test_receipt_only_recovery_preserves_costs_calls_and_completed_verifications(
    database, project, settings, config, monkeypatch
):
    engine, task, run = await seeded_failure(database, project, settings, config)
    import research_engine.workflow.engine as module

    original = module.persist_extraction

    async def fail(*args, **kwargs):
        raise UnsafeURL("Only credential-free HTTP(S) URLs are allowed")

    monkeypatch.setattr(module, "persist_extraction", fail)
    await engine.invoke(run.id)
    monkeypatch.setattr(module, "persist_extraction", original)
    before = await project_snapshot(database, project.id)
    worker_calls, agent_calls = len(engine.worker.calls), len(engine.agents.calls)
    bundle = await inspect_processing(engine, run.id, task.id)
    assert len(bundle.manifest["reused_verifications"]) == 2
    assert (
        bundle.checks["0:0"]["verified"]
        and not bundle.checks["1:0"]["verified"]
        and bundle.checks["2:0"]["verified"]
    )
    assert not (await recover_processing(engine, run.id, task.id))["applied"]
    report = await recover_processing(engine, run.id, task.id, apply=True)
    assert report["paid_calls"] == 0 and report["network_requests"] == 0
    await recover_processing(engine, run.id, task.id, apply=True)  # idempotent persistence
    after = await project_snapshot(database, project.id)
    assert len(after["claims"]) == 3 and len(after["evidence"]) == 2
    assert before["usage"] == after["usage"] and before["budgets"] == after["budgets"]
    assert (
        before["execution_history"] == after["execution_history"]
        and before["runs"] == after["runs"]
    )
    assert len(engine.worker.calls) == worker_calls and len(engine.agents.calls) == agent_calls
    assert (
        len([e for e in after["audit_events"] if e["event"] == "processing_artifacts_recovered"])
        == 1
    )
    # Explicit paid continuation is simulated by synthetic agents: no research/extraction repeats.
    await recover_processing(engine, run.id, task.id, apply=True, allow_paid=True)
    assert len(engine.worker.calls) == worker_calls
    assert engine.agents.calls[agent_calls:] == ["critic", "analyst"]
    continued = await project_snapshot(database, project.id)
    parent = next(r for r in continued["runs"] if r["id"] == str(run.id))
    assert parent["wave"] == 1
    assert len(continued["claims"]) == 3
    new_usage = [u for u in continued["usage"] if u["id"] not in {u["id"] for u in before["usage"]}]
    assert len(new_usage) == 1 and ":processing:" in new_usage[0]["operation_key"]
    old_operation_ids = {
        f"{e['id']}:retry:{e['retry_count']}"
        for e in before["execution_history"]
        if e["task_id"] == str(task.id)
    }
    assert not (old_operation_ids & set(new_usage[0]["details"]["charged_operation_keys"]))
    assert all(Decimal(b["reserved"]) == 0 for b in continued["budgets"])
    assert not [c for c in continued["decisions"] if c["status"] == "approved"]


async def test_recovery_rejects_tampered_or_incompatible_artifact(
    database, project, settings, config, monkeypatch
):
    engine, task, run = await seeded_failure(database, project, settings, config)
    import research_engine.workflow.engine as module

    async def fail(*args, **kwargs):
        raise UnsafeURL("Only credential-free HTTP(S) URLs are allowed")

    monkeypatch.setattr(module, "persist_extraction", fail)
    await engine.invoke(run.id)
    async with database.transaction() as session:
        execution = await session.scalar(
            select(AgentExecution).where(
                AgentExecution.run_id == run.id, AgentExecution.agent == "researcher"
            )
        )
        output = dict(execution.output)
    from pathlib import Path

    await asyncio.to_thread(Path(output["artifact_location"]).write_text, "{}")
    with pytest.raises(ValueError, match="hash mismatch"):
        await inspect_processing(engine, run.id, task.id)
    engine.config.limits.max_seconds += 1
    with pytest.raises(ValueError, match="frozen configuration"):
        await inspect_processing(engine, run.id, task.id)


async def test_processing_preflight_counts_only_new_receipts(database, project, settings, config):
    from research_engine.config import ModelProfile
    from research_engine.db.models import UsageRecord
    from research_engine.services.budgets import BudgetExhausted

    config.models["fixture"] = ModelProfile(
        provider="openai",
        model="fixture",
        api_key_env="UNUSED_TEST_KEY",
        input_per_million=1,
        output_per_million=1,
        max_context_chars=1000,
        max_output_tokens=100,
        timeout=1,
        retries=0,
    )
    config.agents["verifier"] = "fixture"
    engine = Engine(database, settings, config, SyntheticWorker(), SyntheticAgents())
    run = await engine.create_run(project.id, mode="live")
    async with database.transaction() as session:
        task, _ = await TaskRepository(session, project.id).add(
            "Preflight of incremental stage budget"
        )
        task.provenance = {"reservation": "2", "processing_settlement_key": "recovery:test"}
        old = AgentExecution(
            project_id=project.id,
            run_id=run.id,
            task_id=task.id,
            agent="extractor",
            operation_key="already_paid",
            status="completed",
            provider="openai",
            provenance={"estimated_cost": 9, "usage_complete": True},
        )
        new = AgentExecution(
            project_id=project.id,
            run_id=run.id,
            task_id=task.id,
            agent="critic",
            operation_key="new_processing",
            status="completed",
            provider="openai",
            provenance={"estimated_cost": 0.5, "usage_complete": True},
        )
        session.add_all([old, new])
        await session.flush()
        session.add(
            UsageRecord(
                project_id=project.id,
                run_id=run.id,
                task_id=task.id,
                operation_key="historical_attempt",
                provider="openai",
                cost=9,
                details={"charged_operation_keys": [f"{old.id}:retry:0"]},
            )
        )
        new_id = new.id
    await engine._operation_preflight(project.id, run.id, task.id, "verifier", Verification)
    async with database.transaction() as session:
        current = await session.get(AgentExecution, new_id)
        current.provenance = {"estimated_cost": 3, "usage_complete": True}
    with pytest.raises(BudgetExhausted):
        await engine._operation_preflight(project.id, run.id, task.id, "verifier", Verification)
