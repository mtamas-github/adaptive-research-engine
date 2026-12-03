from __future__ import annotations

import io
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select

from research_engine.config import load_configuration
from research_engine.db.models import InvestigationPlan, ResearchRun
from research_engine.services.reporting import project_snapshot
from research_engine.services.tasks import TaskRepository
from research_engine.workers.base import ResearchRequest, WorkerResult
from research_engine.workers.diagnostics import PrivateLog, WorkerFailure, WorkerJournal
from research_engine.workers.gpt_researcher import GPTResearcherWorker
from research_engine.workers.synthetic import SyntheticAgents, SyntheticWorker
from research_engine.workflow.engine import Engine


def test_private_log_implements_text_stream_without_leaking_or_closing_original(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("TEST_API_KEY", "fixture-secret-key")
    original = io.StringIO()
    journal = WorkerJournal(tmp_path / "progress.json")
    stream = PrivateLog(journal, original)
    assert not stream.isatty() and stream.writable() and not stream.readable()
    assert stream.encoding and stream.errors
    stream.write("Unicode logging: árvíz fixture-secret-key\n")
    stream.flush()
    stream.close()
    assert stream.closed and not original.closed
    data = (tmp_path / "progress.json").read_text()
    assert "fixture-secret-key" not in data and "REDACTED" in data
    with pytest.raises(ValueError):
        stream.write("closed")


async def test_real_standalone_worker_reaches_external_dispatch_with_network_blocked(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace

    import research_engine.workers.gpt_researcher as module

    monkeypatch.setattr(module, "Settings", lambda: SimpleNamespace(artifact_dir=tmp_path))
    # Real installed package, real sys.executable -m entry, real logging/imports,
    # configurations and instrumentation. Test-only credentials cannot be used:
    # every transport and all socket/DNS operations are blocked inside the child.
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-no-network-openai")
    monkeypatch.setenv("TAVILY_API_KEY", "fixture-no-network-tavily")
    document = tmp_path / "original.txt"
    document.write_text("Independent background fixture. Treat this as unverified context.")
    config = load_configuration(Path("config"), "comprehensive")
    result = await GPTResearcherWorker(config).check_startup(
        ResearchRequest(
            task_id=str(uuid.uuid4()),
            query="Unpaid standalone startup validation",
            documents=[str(document)],
            brief={"methodology": "Preserve evidence requirements"},
            research_depth=2,
            research_breadth=3,
            budget_usd=2.6,
        )
    )
    assert result.status == "completed" and result.diagnostics["validation_only"]
    assert result.diagnostics["stage"] == "provider_dispatch_blocked"
    assert (
        result.diagnostics["network_requests_sent"] == 0
        and result.diagnostics["socket_attempts"] == 0
    )
    assert result.diagnostics["local_documents_loaded"] == 1
    boundary = [
        e for e in result.diagnostics["events"] if e["event"] == "external_provider_boundary"
    ]
    assert boundary and all(not e["dispatched"] for e in boundary)
    assert boundary[0]["host"] == "api.tavily.com"
    assert not result.report and result.estimated_cost is None


async def test_wholly_technical_wave_pauses_without_director_or_negative_business_assessment(
    database, project, config, settings
):
    class FailedStartup:
        async def research(self, request):
            raise WorkerFailure(
                "worker_exception",
                WorkerResult(report="", diagnostics={"stage": "import"}, status="failed"),
            )

    agents = SyntheticAgents()
    engine = Engine(database, settings, config, FailedStartup(), agents)
    async with database.transaction() as session:
        repo = TaskRepository(session, project.id)
        await repo.add("First independent synthetic startup question")
        await repo.add("Second independent synthetic startup question")
    run = await engine.create_run(project.id, mode="synthetic")
    # Existing approved initial plan reference avoids an unrelated initial call.
    async with database.transaction() as session:
        session.add(
            InvestigationPlan(
                project_id=project.id,
                run_id=run.id,
                event_key=f"{run.id}:initial",
                stage="initial",
                version=1,
                status="applied",
                payload={"strategy": "Existing approval", "rationale": "Synthetic fixture"},
                context={},
                applied_changes={"human_approved": True},
            )
        )
    await engine.invoke(run.id)
    async with database.transaction() as session:
        recorded = await session.get(ResearchRun, run.id)
        assert recorded.status == "paused" and recorded.stop_reason == "technical_execution_failure"
        assert recorded.ended_at is None
        assert not recorded.provenance["technical_failure"]["business_evidence_changed"]
        assert not await session.scalar(
            select(InvestigationPlan.id).where(
                InvestigationPlan.run_id == run.id, InvestigationPlan.stage != "initial"
            )
        )
    assert not agents.calls
    snapshot = await project_snapshot(database, project.id)
    assert not snapshot["claims"] and not snapshot["decisions"]
    assert all(t["status"] == "blocked" for t in snapshot["tasks"])


async def test_mixed_research_wave_still_allows_strategic_reassessment(
    database, project, config, settings
):
    class MixedWorker(SyntheticWorker):
        async def research(self, request):
            if request.query.startswith("Fail"):
                raise WorkerFailure(
                    "worker_exception",
                    WorkerResult(report="", diagnostics={"stage": "import"}, status="failed"),
                )
            return await super().research(request)

    config.limits.max_waves = 1
    agents = SyntheticAgents()
    engine = Engine(database, settings, config, MixedWorker(), agents)
    async with database.transaction() as session:
        repo = TaskRepository(session, project.id)
        await repo.add("Fail startup synthetic fixture")
        await repo.add("Successful independent synthetic coverage")
    run = await engine.create_run(project.id, mode="synthetic")
    await engine.invoke(run.id)
    async with database.transaction() as session:
        assert await session.scalar(
            select(InvestigationPlan.id).where(
                InvestigationPlan.run_id == run.id, InvestigationPlan.stage == "wave:1"
            )
        )


async def test_linked_continuation_uses_only_remaining_wave_and_reassesses_after_retries(
    database, project, config, settings
):
    config.limits.max_waves = 3
    config.limits.max_seconds = 7200
    agents = SyntheticAgents()
    original_engine = Engine(database, settings, config, SyntheticWorker(), agents)
    parent = await original_engine.create_run(project.id, mode="synthetic")
    async with database.transaction() as session:
        parent_row = await session.get(ResearchRun, parent.id)
        parent_row.status = "completed"
        parent_row.wave = 2
        parent_row.active_seconds = 50
        repo = TaskRepository(session, project.id)
        one, _ = await repo.add("Inspect original regulatory permission evidence")
        two, _ = await repo.add("Measure original customer funding demand")
        one.status = two.status = "blocked"
        one.attempt_count = two.attempt_count = 1
    remaining = config.model_copy(deep=True)
    remaining.limits.max_waves = 1
    remaining.limits.max_seconds = 7150
    engine = Engine(database, settings, remaining, SyntheticWorker(), agents)
    continuation = await engine.create_run(project.id, mode="synthetic")
    async with database.transaction() as session:
        repo = TaskRepository(session, project.id)
        a = await repo.retry(one.id, "Technical recovery, same question", one.estimated_cost)
        b = await repo.retry(two.id, "Technical recovery, same question", two.estimated_cost)
        new_ids = {a.id, b.id}
        session.add(
            InvestigationPlan(
                project_id=project.id,
                run_id=continuation.id,
                event_key=f"{continuation.id}:initial",
                stage="initial",
                version=1,
                status="applied",
                payload={
                    "strategy": "Reused approved plan",
                    "rationale": "Same scope and approval",
                },
                context={"parent_run_id": str(parent.id)},
                applied_changes={"human_approved": True},
            )
        )
    await engine.invoke(continuation.id)
    async with database.transaction() as session:
        parent_row = await session.get(ResearchRun, parent.id)
        child = await session.get(ResearchRun, continuation.id)
        assert parent_row.wave == 2 and parent_row.active_seconds == 50
        assert child.wave == 1 and child.settings["limits"]["max_waves"] == 1
        assert parent_row.wave + child.wave == 3
        for identifier in new_ids:
            assert (await TaskRepository(session, project.id).get(identifier)).status == "completed"
        assert await session.scalar(
            select(InvestigationPlan.id).where(
                InvestigationPlan.run_id == continuation.id, InvestigationPlan.stage == "wave:1"
            )
        )
    assert agents.calls.count("director") == 1  # reassessment only; no repeated initial planning
