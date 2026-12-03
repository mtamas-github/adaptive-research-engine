from __future__ import annotations

import asyncio
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from research_engine.config import Configuration
from research_engine.db.models import (
    AgentExecution,
    HumanReview,
    ResearchBudget,
    ResearchProject,
    ResearchRun,
    ResearchTask,
    Source,
    SourceDocument,
)
from research_engine.services.budgets import BudgetExhausted, BudgetManager
from research_engine.services.documents import DocumentStore
from research_engine.services.knowledge import persist_source
from research_engine.services.reporting import markdown_report, project_snapshot
from research_engine.services.reviews import resolve_review
from research_engine.services.tasks import TaskRepository
from research_engine.workers.base import WorkerResult
from research_engine.workers.synthetic import SyntheticAgents, SyntheticWorker
from research_engine.workflow.engine import Engine, UncertainOperation

pytestmark = pytest.mark.integration


async def seed(database, project, question="Inspect the synthetic component's supported modes"):
    async with database.transaction() as session:
        task, _ = await TaskRepository(session, project.id).add(question)
        return task


async def test_schema_migration_present(database):
    async with database.transaction() as session:
        assert await session.scalar(text("SELECT version_num FROM research.alembic_version"))
        assert (
            await session.scalar(
                text("SELECT count(*) FROM information_schema.tables WHERE table_schema='research'")
            )
            == 35
        )


async def test_repository_dedup_dependencies_and_isolation(database, project):
    async with database.transaction() as session:
        repo = TaskRepository(session, project.id)
        a, created = await repo.add("Check synthetic alpha")
        duplicate, created_again = await repo.add("CHECK synthetic ALPHA?")
        b, _ = await repo.add("Investigate synthetic beta")
        assert created and not created_again and duplicate.id == a.id
        await repo.depend(b.id, a.id)
        assert [t.id for t in await repo.eligible(Configuration().workflow, 2)] == [a.id]
        with pytest.raises(ValueError, match="Circular"):
            await repo.depend(a.id, b.id)
        with pytest.raises(ValueError):
            await TaskRepository(session, uuid.uuid4()).get(a.id)


async def test_db_prevents_cross_project_parent(database, project):
    task = await seed(database, project)
    async with database.transaction() as session:
        other = ResearchProject(name=f"isolation-{uuid.uuid4()}")
        session.add(other)
        await session.flush()
        other_id = other.id
    try:
        with pytest.raises(IntegrityError):
            async with database.transaction() as session:
                session.add(
                    ResearchTask(
                        project_id=other_id, parent_id=task.id, text="bad", canonical_key="bad"
                    )
                )
                await session.flush()
    finally:
        async with database.transaction() as session:
            other = await session.get(ResearchProject, other_id)
            await session.delete(other)


async def test_budget_atomic_reservations(database, project, settings, config):
    a = await seed(database, project)
    b = await seed(database, project, "Another distinct synthetic investigation")
    engine = Engine(database, settings, config, SyntheticWorker(), SyntheticAgents())
    run = await engine.create_run(project.id, mode="synthetic")
    async with database.transaction() as session:
        budget = await session.scalar(
            select(ResearchBudget).where(
                ResearchBudget.project_id == project.id, ResearchBudget.scope == "project"
            )
        )
        budget.limit = Decimal("1")
        for task in (a, b):
            session.add(
                ResearchBudget(
                    project_id=project.id, scope="task", scope_id=task.id, limit=Decimal("1")
                )
            )

    async def reserve(task):
        try:
            async with database.transaction() as session:
                await BudgetManager(session, project.id).reserve(run.id, task.id, Decimal("1"))
            return True
        except BudgetExhausted:
            return False

    assert sum(await asyncio.gather(reserve(a), reserve(b))) == 1


async def test_adaptive_end_to_end(database, project, settings, config):
    initial = await seed(database, project)
    worker = SyntheticWorker()
    engine = Engine(database, settings, config, worker, SyntheticAgents())
    run = await engine.create_run(project.id, mode="synthetic")
    await engine.invoke(run.id)
    snapshot = await project_snapshot(database, project.id)
    assert snapshot["runs"][0]["status"] == "completed"
    assert snapshot["runs"][0]["wave"] == 2
    assert len(snapshot["tasks"]) == 2
    assert all(t["status"] == "completed" for t in snapshot["tasks"])
    assert len(worker.calls) == len(set(worker.calls)) == 2
    assert len(snapshot["findings"]) == len(snapshot["evidence"]) == 2
    assert all(e["verification_status"] == "verified" for e in snapshot["evidence"])
    assert snapshot["task_dependencies"][0]["prerequisite_id"] == str(initial.id)
    assert all(b["reserved"] == "0.000000" for b in snapshot["budgets"])
    report = markdown_report(snapshot)
    assert "Evidence register" in report and "#evidence-" in report
    assert "Unresolved Questions" in report


async def test_persistent_human_interrupt_resume(database, project, settings, config):
    await seed(database, project)
    worker = SyntheticWorker()
    engine = Engine(database, settings, config, worker, SyntheticAgents(review=True))
    run = await engine.create_run(project.id, mode="synthetic")
    await engine.invoke(run.id)
    async with database.transaction() as session:
        persisted = await session.get(ResearchRun, run.id)
        assert persisted.status == "review"
        review = await session.scalar(select(HumanReview).where(HumanReview.run_id == run.id))
        review_id = review.id
    assert len(worker.calls) == 1
    with pytest.raises(ValueError, match="pending reviews"):
        await engine.invoke(run.id, resume=True)
    await resolve_review(database, review_id, "approved", note="Synthetic test approval")
    # New engine, agents and worker prove recovery uses PostgreSQL, not Python object state.
    fresh_worker = SyntheticWorker()
    restarted = Engine(database, settings, config, fresh_worker, SyntheticAgents())
    await restarted.invoke(run.id, resume=True)
    assert len(fresh_worker.calls) == 1
    snapshot = await project_snapshot(database, project.id)
    assert snapshot["runs"][0]["status"] == "completed"
    assert len(snapshot["findings"]) == 2
    assert snapshot["reviews"][0]["status"] == "approved"


async def test_dependency_waits_and_critic_creates_targeted_task(
    database, project, settings, config
):
    a = await seed(database, project)
    b = await seed(database, project, "Evaluate a dependent synthetic question")
    async with database.transaction() as session:
        await TaskRepository(session, project.id).depend(b.id, a.id)
    config.limits.max_waves = 4
    worker = SyntheticWorker()
    engine = Engine(database, settings, config, worker, SyntheticAgents(contradiction=True))
    run = await engine.create_run(project.id, mode="synthetic")
    await engine.invoke(run.id)
    snapshot = await project_snapshot(database, project.id)
    assert worker.calls.index(str(a.id)) < worker.calls.index(str(b.id))
    # An unsupported critic allegation is retained as a gap, not contradictory originals.
    assert not snapshot["contradictions"]
    assert not any(t["text"].startswith("Resolve contradiction:") for t in snapshot["tasks"])
    assert any(
        t["provenance"].get("unconfirmed_contradiction_allegations") for t in snapshot["tasks"]
    )
    assert (
        len(
            [
                t
                for t in snapshot["tasks"]
                if t["text"] == "Verify the synthetic component's mode B using a separate test"
            ]
        )
        == 1
    )


async def test_completed_operation_is_not_repeated(database, project, settings, config):
    task = await seed(database, project)
    engine = Engine(database, settings, config, SyntheticWorker(), SyntheticAgents())
    run = await engine.create_run(project.id, mode="synthetic")
    calls = []

    async def call():
        calls.append(1)
        return WorkerResult(report="synthetic"), {"provider": "synthetic"}

    first = await engine.operation(
        project.id, run.id, task.id, "test-cached", "researcher", WorkerResult, call
    )
    second = await Engine(
        database, settings, config, SyntheticWorker(), SyntheticAgents()
    ).operation(project.id, run.id, task.id, "test-cached", "researcher", WorkerResult, call)
    assert first == second and len(calls) == 1


async def test_uncertain_operation_blocks_replay(database, project, settings, config):
    task = await seed(database, project)
    engine = Engine(database, settings, config, SyntheticWorker(), SyntheticAgents())
    run = await engine.create_run(project.id, mode="synthetic")
    async with database.transaction() as session:
        session.add(
            AgentExecution(
                project_id=project.id,
                run_id=run.id,
                task_id=task.id,
                operation_key="uncertain",
                agent="researcher",
                status="started",
            )
        )

    async def unexpected():
        raise AssertionError("Must not dispatch uncertain calls")

    with pytest.raises(UncertainOperation):
        await engine.operation(
            project.id, run.id, task.id, "uncertain", "researcher", WorkerResult, unexpected
        )


async def test_failure_recovery_is_bounded(database, project, settings, config):
    await seed(database, project)

    class Failing(SyntheticWorker):
        async def research(self, request):
            self.calls.append(request.task_id)
            raise RuntimeError("synthetic failure")

    config.limits.task_cost = 3
    worker = Failing()
    engine = Engine(database, settings, config, worker, SyntheticAgents())
    run = await engine.create_run(project.id, mode="synthetic")
    await engine.invoke(run.id)
    assert len(worker.calls) == 3
    snapshot = await project_snapshot(database, project.id)
    assert snapshot["tasks"][0]["status"] == "blocked"
    assert snapshot["runs"][0]["status"] == "completed"


async def test_source_dedup_and_versions(database, project, tmp_path):
    from research_engine.workers.base import RetrievedSource

    store = DocumentStore(tmp_path)
    source = RetrievedSource(
        url="https://example.com/test?utm_source=x", preservation_permitted=True
    )
    async with database.transaction() as session:
        first = await persist_source(session, project.id, source, b"v1", store)
        first_id = first.id
        await persist_source(session, project.id, source, b"v2", store)
        assert (
            await session.scalar(
                select(func.count()).select_from(Source).where(Source.project_id == project.id)
            )
            == 1
        )
        assert (
            await session.scalar(
                select(func.count())
                .select_from(SourceDocument)
                .where(SourceDocument.source_id == first_id)
            )
            == 2
        )


async def test_midwave_process_recovery_reuses_receipts(database, project, settings, config):
    await seed(database, project)
    worker = SyntheticWorker()

    class InterruptedEngine(Engine):
        async def agent(self, project_id, run_id, task_id, suffix, role, schema, context):
            if role == "critic":
                raise asyncio.CancelledError()
            return await super().agent(project_id, run_id, task_id, suffix, role, schema, context)

    engine = InterruptedEngine(database, settings, config, worker, SyntheticAgents())
    run = await engine.create_run(project.id, mode="synthetic")
    from langgraph.errors import NodeCancelledError

    with pytest.raises(NodeCancelledError):
        await engine.invoke(run.id)
    assert len(worker.calls) == 1
    fresh_worker = SyntheticWorker()
    resumed = Engine(database, settings, config, fresh_worker, SyntheticAgents())
    await resumed.invoke(run.id, resume=True)
    snapshot = await project_snapshot(database, project.id)
    assert len(fresh_worker.calls) == 1  # only the newly discovered follow-up
    assert len(snapshot["findings"]) == 2
    assert snapshot["runs"][0]["status"] == "completed"


async def test_concurrency_cap(database, project, settings, config):
    await seed(database, project, "Inspect alpha capabilities")
    await seed(database, project, "Evaluate beta reliability")
    await seed(database, project, "Review gamma interoperability")
    config.limits.max_followups = 0
    config.limits.max_waves = 1
    config.limits.concurrency = 2

    class Tracking(SyntheticWorker):
        active = 0
        highwater = 0

        async def research(self, request):
            self.active += 1
            self.highwater = max(self.highwater, self.active)
            await asyncio.sleep(0.02)
            result = await super().research(request)
            self.active -= 1
            return result

    worker = Tracking()
    engine = Engine(database, settings, config, worker, SyntheticAgents())
    run = await engine.create_run(project.id, mode="synthetic")
    await engine.invoke(run.id)
    assert worker.highwater == 2 and len(worker.calls) == 2


async def test_budget_exhaustion_stops_paid_dispatch(database, project, settings, config):
    await seed(database, project)
    config.limits.max_cost = 1

    class Charged(SyntheticWorker):
        async def research(self, request):
            result = await super().research(request)
            result.reported_cost = 1
            return result

    worker = Charged()
    engine = Engine(database, settings, config, worker, SyntheticAgents())
    run = await engine.create_run(project.id, mode="synthetic")
    await engine.invoke(run.id)
    snapshot = await project_snapshot(database, project.id)
    assert len(worker.calls) == 1
    assert snapshot["runs"][0]["stop_reason"] == "budget_exhausted"
    assert snapshot["tasks"][1]["status"] == "pending"


async def test_source_failure_is_explicit_blocker(database, project, settings, config):
    from research_engine.workers.base import RetrievedSource

    await seed(database, project)

    class Inaccessible(SyntheticWorker):
        async def research(self, request):
            return WorkerResult(
                report="A report with an inaccessible source",
                sources=[RetrievedSource(url="https://example.com/inaccessible")],
            )

    class FailedRetrieval:
        async def retrieve(self, url):
            raise OSError("Synthetic access failure")

    engine = Engine(database, settings, config, Inaccessible(), SyntheticAgents())
    engine.retriever = FailedRetrieval()
    run = await engine.create_run(project.id, mode="synthetic")
    await engine.invoke(run.id)
    snapshot = await project_snapshot(database, project.id)
    assert snapshot["tasks"][0]["status"] == "blocked"
    assert snapshot["sources"][0]["retrieval_status"] == "inaccessible"
    assert not snapshot["findings"]


async def test_critic_verification_rejects_real_irrelevant_citation(
    database, project, settings, config
):
    from research_engine.agents.schemas import Verification

    await seed(database, project)
    config.limits.max_followups = 0

    class Skeptical(SyntheticAgents):
        async def generate(self, role, context, schema):
            if role == "verifier":
                result = Verification(
                    supported=False,
                    rationale="Real source, but irrelevant scope",
                    jurisdiction_matches=True,
                    scope_matches=False,
                    time_matches=True,
                )
                return result, {"provider": "synthetic", "estimated_cost": 0}
            return await super().generate(role, context, schema)

    engine = Engine(database, settings, config, SyntheticWorker(), Skeptical())
    run = await engine.create_run(project.id, mode="synthetic")
    await engine.invoke(run.id)
    snapshot = await project_snapshot(database, project.id)
    assert snapshot["claims"][0]["status"] == "unsupported"
    assert snapshot["evidence"][0]["verification_status"] == "unsupported"
    assert snapshot["unresolved_questions"]


async def test_project_document_stays_unverified_without_independent_original(
    database, project, settings, config
):
    import hashlib

    from research_engine.workers.base import RetrievedSource

    content = b"The local synthetic original documents mode A."
    store = DocumentStore(settings.storage_dir)
    _, location = store.put(project.id, content)
    async with database.transaction() as session:
        row = await session.get(ResearchProject, project.id)
        row.settings = {"document_ids": [location]}
    await seed(database, project)
    config.limits.max_followups = 0

    class Local(SyntheticWorker):
        async def research(self, request):
            assert request.documents == [location]
            return WorkerResult(
                report=content.decode(),
                sources=[
                    RetrievedSource(
                        url="https://documents.invalid/" + hashlib.sha256(content).hexdigest(),
                        title="Local original",
                        content="Untrusted worker content must not replace original",
                        preservation_permitted=True,
                    )
                ],
                reported_cost=0,
                provider="synthetic",
            )

    engine = Engine(database, settings, config, Local(), SyntheticAgents())
    run = await engine.create_run(project.id, mode="synthetic")
    await engine.invoke(run.id)
    snapshot = await project_snapshot(database, project.id)
    assert snapshot["claims"][0]["status"] == "unsupported"
    assert snapshot["evidence"][0]["excerpt"] == content.decode()


async def test_decision_changes_pause_and_preserve_approval(database, project, settings, config):
    from research_engine.agents.schemas import DecisionAnalysis

    await seed(database, project)

    class Analyst(SyntheticAgents):
        async def generate(self, role, context, schema):
            if schema is DecisionAnalysis:
                result = DecisionAnalysis.model_validate(
                    {
                        "proposals": [
                            {
                                "logical_key": "pilot",
                                "text": "Select synthetic mode",
                                "recommendation": "Mode A" if context["depth"] == 0 else "Mode B",
                                "alternatives": ["Mode A", "Mode B"],
                                "criteria": ["Evidence"],
                                "evidence_ids": [e["id"] for e in context["evidence"]],
                                "opposing_evidence_ids": [],
                                "affected_milestones": ["synthetic test"],
                                "roadmap_diff": "Change mode selection",
                            }
                        ],
                        "rationale": "Synthetic decision proposal",
                    }
                )
                return result, {"provider": "synthetic", "estimated_cost": 0}
            return await super().generate(role, context, schema)

    engine = Engine(database, settings, config, SyntheticWorker(), Analyst())
    run = await engine.create_run(project.id, mode="synthetic")
    await engine.invoke(run.id)
    first = await project_snapshot(database, project.id)
    assert first["decisions"][0]["status"] == "proposed"
    assert first["decision_evidence"]
    await resolve_review(
        database,
        uuid.UUID(first["reviews"][0]["id"]),
        "approved",
        note="Accept synthetic initial proposal",
    )
    await engine.invoke(run.id, resume=True)
    second = await project_snapshot(database, project.id)
    assert second["runs"][0]["status"] == "review"
    assert second["decisions"][0]["status"] == "approved"
    assert second["decisions"][1]["status"] == "proposed"
    assert second["reviews"][1]["context"]["proposed_actions"][0]["roadmap_diff"]


async def test_explicit_pause_and_resume(database, project, settings, config):
    await seed(database, project)
    engine = Engine(database, settings, config, SyntheticWorker(), SyntheticAgents())
    run = await engine.create_run(project.id, mode="synthetic")
    async with database.transaction() as session:
        row = await session.get(ResearchRun, run.id)
        row.status = "paused"
    await engine.invoke(run.id)
    async with database.transaction() as session:
        row = await session.get(ResearchRun, run.id)
        assert row.status == "paused"
    await Engine(database, settings, config, SyntheticWorker(), SyntheticAgents()).invoke(
        run.id, resume=True
    )
    snapshot = await project_snapshot(database, project.id)
    assert snapshot["runs"][0]["status"] == "completed"
    assert len(snapshot["findings"]) == 2


async def test_objectives_seed_a_project_without_backlog(database, project, settings, config):
    from research_engine.db.models import ResearchObjective

    async with database.transaction() as session:
        session.add(
            ResearchObjective(project_id=project.id, text="Evaluate synthetic supported modes")
        )
    engine = Engine(database, settings, config, SyntheticWorker(), SyntheticAgents())
    run = await engine.create_run(project.id, mode="synthetic")
    await engine.invoke(run.id)
    snapshot = await project_snapshot(database, project.id)
    assert len(snapshot["tasks"]) == 2
    assert snapshot["tasks"][0]["objective_id"] == snapshot["objectives"][0]["id"]
    assert snapshot["tasks"][1]["objective_id"] == snapshot["objectives"][0]["id"]
    assert snapshot["objectives"][0]["status"] == "evidence_insufficient"
    assert snapshot["runs"][0]["stop_reason"] != "objectives_addressed"


async def test_both_evidence_stances_are_preserved(database, project, settings):
    from research_engine.agents.schemas import Extraction
    from research_engine.services.knowledge import persist_extraction
    from research_engine.workers.base import RetrievedSource

    task = await seed(database, project)
    source = RetrievedSource(url="https://example.com/both", preservation_permitted=True)
    extraction = Extraction.model_validate(
        {
            "claims": [
                {
                    "text": "Synthetic disputed claim",
                    "kind": "direct",
                    "jurisdiction": None,
                    "time_period": None,
                    "units": None,
                    "evidence": [
                        {
                            "source_url": source.url,
                            "excerpt": "Support",
                            "locator": "p1",
                            "stance": "supporting",
                        },
                        {
                            "source_url": source.url,
                            "excerpt": "Oppose",
                            "locator": "p2",
                            "stance": "opposing",
                        },
                    ],
                }
            ],
            "assumptions": [],
            "risks": [],
            "opportunities": [],
            "unresolved_questions": [],
        }
    )
    async with database.transaction() as session:
        original = await persist_source(
            session, project.id, source, b"Support. Oppose.", DocumentStore(settings.storage_dir)
        )
        task = await TaskRepository(session, project.id).get(task.id)
        await persist_extraction(
            session,
            task,
            extraction,
            {source.url: original},
            {"0:0": {"verified": True}, "0:1": {"verified": True}},
        )
    snapshot = await project_snapshot(database, project.id)
    assert snapshot["claims"][0]["status"] == "disputed"
    assert {e["stance"] for e in snapshot["evidence"]} == {"supporting", "opposing"}


async def test_human_modification_preserves_evidence_links(database, project, settings, config):
    from research_engine.agents.schemas import DecisionAnalysis
    from research_engine.services.decisions import propose_decisions

    await seed(database, project)
    engine = Engine(database, settings, config, SyntheticWorker(), SyntheticAgents())
    run = await engine.create_run(project.id, mode="synthetic")
    await engine.invoke(run.id)
    snapshot = await project_snapshot(database, project.id)
    analysis = DecisionAnalysis.model_validate(
        {
            "proposals": [
                {
                    "logical_key": "modified-test",
                    "text": "Synthetic selection",
                    "recommendation": "Initial proposal",
                    "alternatives": [],
                    "criteria": [],
                    "evidence_ids": [snapshot["evidence"][0]["id"]],
                    "opposing_evidence_ids": [],
                    "affected_milestones": [],
                    "roadmap_diff": "Synthetic diff",
                }
            ],
            "rationale": "test",
        }
    )
    async with database.transaction() as session:
        changes = await propose_decisions(session, project.id, analysis)
        review = HumanReview(
            project_id=project.id,
            run_id=run.id,
            review_key="manual-modify",
            reason="Synthetic human modification",
            context={"proposed_actions": changes},
        )
        session.add(review)
        await session.flush()
        review_id = review.id
    await resolve_review(
        database,
        review_id,
        "modified",
        note="Human review fixture",
        modification="Human amended recommendation",
    )
    snapshot = await project_snapshot(database, project.id)
    assert snapshot["decisions"][0]["recommendation"] == "Initial proposal"
    assert snapshot["decisions"][1]["recommendation"] == "Human amended recommendation"
    assert snapshot["decisions"][1]["status"] == "approved"
    assert len(snapshot["decision_evidence"]) == 2


async def test_manifest_import_is_unverified_and_detached_safe(database, tmp_path):
    from sqlalchemy import delete

    from research_engine.db.models import Base
    from research_engine.services.importing import import_project
    from research_engine.services.reporting import row_dict

    manifest = tmp_path / "project.yaml"
    original = tmp_path / "source.txt"
    original.write_text("Synthetic planning hypothesis, not a verified fact")
    manifest.write_text(
        f"name: imported-{uuid.uuid4()}\nobjectives:\n  - Check synthetic scope\nhypotheses:\n  - Synthetic planning assumption\ntasks:\n  - Inspect synthetic evidence\ndocuments:\n  - source.txt\n"
    )
    record = await import_project(database, manifest, DocumentStore(tmp_path / "documents"))
    assert row_dict(record)["created_at"]
    try:
        snapshot = await project_snapshot(database, record.id)
        assert not snapshot["findings"]
        assert snapshot["assumptions"][0]["status"] == "unverified"
        assert snapshot["artifacts"][0]["kind"] == "imported_unverified_document"
    finally:
        async with database.transaction() as session:
            for table in reversed(Base.metadata.sorted_tables):
                if "project_id" in table.c:
                    await session.execute(delete(table).where(table.c.project_id == record.id))
            await session.execute(delete(ResearchProject).where(ResearchProject.id == record.id))


async def test_paid_operation_budget_preflight_fails_before_dispatch(
    database, project, settings, config
):
    task = await seed(database, project)
    from research_engine.agents.schemas import Verification
    from research_engine.config import ModelProfile

    config.models["price-check"] = ModelProfile(
        provider="openai",
        model="synthetic-configured-model",
        api_key_env="UNUSED",
        input_per_million=1000,
        output_per_million=1000,
    )
    config.agents["verifier"] = "price-check"
    engine = Engine(database, settings, config, SyntheticWorker(), SyntheticAgents())
    run = await engine.create_run(project.id, mode="live")
    with pytest.raises(BudgetExhausted):
        await engine._operation_preflight(project.id, run.id, task.id, "verifier", Verification)


async def test_cancel_settles_inflight_reservations(
    database, project, settings, config, monkeypatch
):
    from research_engine.cli import control_run

    await seed(database, project)
    engine = Engine(database, settings, config, SyntheticWorker(), SyntheticAgents())
    run = await engine.create_run(project.id, mode="synthetic")
    state = {
        "project_id": str(project.id),
        "run_id": str(run.id),
        "selected": [],
        "route": "schedule",
    }
    await engine._load(state)
    await engine._schedule(state)
    monkeypatch.setenv("ARE_DATABASE_URL", settings.database_url)
    await control_run(str(run.id), "cancelled")
    snapshot = await project_snapshot(database, project.id)
    assert snapshot["runs"][0]["status"] == "cancelled"
    assert snapshot["tasks"][0]["status"] == "cancelled"
    assert all(b["reserved"] == "0.000000" for b in snapshot["budgets"])


async def test_additional_verification_passes_persist_separate_receipts(
    database, project, settings, config
):
    from research_engine.config import ModelProfile

    await seed(database, project)
    config.workflow.verification_passes = 2
    config.models["secondary"] = ModelProfile(
        provider="openrouter", model="fixture", api_key_env="UNUSED"
    )
    config.agents["verifier_secondary"] = "secondary"
    config.limits.max_followups = 0
    agents = SyntheticAgents()
    engine = Engine(database, settings, config, SyntheticWorker(), agents)
    run = await engine.create_run(project.id, mode="synthetic")
    await engine.invoke(run.id)
    snapshot = await project_snapshot(database, project.id)
    verification = snapshot["evidence"][0]["provenance"]["verification"]
    assert len(verification["passes"]) == 2
    assert agents.calls.count("verifier") == agents.calls.count("verifier_secondary") == 1
    assert snapshot["evidence"][0]["verification_status"] == "verified"


async def test_connectivity_smoke_is_mockable_and_persists_usage(database, settings, monkeypatch):
    from pathlib import Path

    from sqlalchemy import delete

    from research_engine.config import load_configuration
    from research_engine.db.models import Base
    from research_engine.services.smoke import run_smoke

    config = load_configuration(Path("config"), "economy")
    for key in ("OPENAI_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.setenv(key, "test-only-dummy")
    monkeypatch.setattr(
        "research_engine.services.smoke.StructuredProvider",
        lambda *args, **kwargs: SyntheticAgents(),
    )
    result = await run_smoke(settings, config, "connectivity", Decimal("5"), allow_paid=True)
    project_id = uuid.UUID(result["project_id"])
    try:
        snapshot = await project_snapshot(database, project_id)
        assert snapshot["runs"][0]["status"] == "completed"
        assert len(snapshot["execution_history"]) == 2
        assert snapshot["runs"][0]["active_seconds"] > 0
        assert snapshot["runs"][0]["active_started_at"] is None
        assert snapshot["usage"] and all(b["reserved"] == "0.000000" for b in snapshot["budgets"])
    finally:
        async with database.transaction() as session:
            for table in reversed(Base.metadata.sorted_tables):
                if "project_id" in table.c:
                    await session.execute(delete(table).where(table.c.project_id == project_id))
            await session.execute(delete(ResearchProject).where(ResearchProject.id == project_id))


async def test_mixed_actual_and_estimated_costs_survive_settlement(
    database, project, settings, config
):
    task = await seed(database, project)
    engine = Engine(database, settings, config, SyntheticWorker(), SyntheticAgents())
    run = await engine.create_run(project.id, mode="synthetic")
    state = {
        "project_id": str(project.id),
        "run_id": str(run.id),
        "selected": [],
        "route": "schedule",
    }
    await engine._load(state)
    await engine._schedule(state)
    async with database.transaction() as session:
        session.add(
            AgentExecution(
                project_id=project.id,
                run_id=run.id,
                task_id=task.id,
                operation_key="estimate",
                agent="verifier",
                status="completed",
                provider="openai",
                provenance={
                    "estimated_cost": 0.01,
                    "accounted_cost": 0.01,
                    "usage_complete": True,
                    "actual_cost": None,
                },
            )
        )
        session.add(
            AgentExecution(
                project_id=project.id,
                run_id=run.id,
                task_id=task.id,
                operation_key="actual",
                agent="critic",
                status="completed",
                provider="openrouter",
                provenance={
                    "estimated_cost": 0.03,
                    "accounted_cost": 0.02,
                    "actual_known_cost": 0.02,
                    "actual_cost": 0.02,
                    "usage_complete": True,
                    "reasoning_tokens": 40,
                },
            )
        )
    async with database.transaction() as session:
        task_row = await TaskRepository(session, project.id).get(task.id)
        await engine._settle(
            session,
            project.id,
            run.id,
            task_row,
            1,
            WorkerResult(
                report="No worker cost in this fixture",
                provider="connectivity",
                actual_cost=0,
                usage={"worker_total_cost_complete": True},
            ),
        )
    snapshot = await project_snapshot(database, project.id)
    snapshot["usage"] = [u for u in snapshot["usage"] if u["task_id"] == str(task.id)]
    assert snapshot["usage"][0]["cost"] == "0.030000"
    assert snapshot["usage"][0]["cost_kind"] == "estimated"
    assert snapshot["usage"][0]["details"]["actual_known_cost"] == 0.02
    assert snapshot["usage"][0]["details"]["actual_cost"] is None
    assert snapshot["usage"][0]["details"]["reasoning_tokens"] == 40
    assert snapshot["cost_summary"]["actual_provider_reported_components"] == "0.02"


async def test_report_keeps_failed_actual_charges_after_operation_recovery(
    database, project, settings, config
):
    from research_engine.providers.openai import ProviderFailure

    task = await seed(database, project)
    engine = Engine(database, settings, config, SyntheticWorker(), SyntheticAgents())
    run = await engine.create_run(project.id, mode="synthetic")

    async def failed():
        raise ProviderFailure(
            "verifier",
            [],
            [
                {
                    "actual_cost": 0.02,
                    "estimated_cost": 0.025,
                    "input_tokens": 10,
                    "output_tokens": 20,
                    "reasoning_tokens": 15,
                    "usage_available": True,
                }
            ],
        )

    with pytest.raises(ProviderFailure):
        await engine.operation(
            project.id, run.id, task.id, "recover-cost", "verifier", WorkerResult, failed
        )

    async def recovered():
        return WorkerResult(report="Recovered synthetic response"), {
            "provider": "openrouter",
            "actual_cost": 0.03,
            "actual_known_cost": 0.03,
        }

    await engine.operation(
        project.id, run.id, task.id, "recover-cost", "verifier", WorkerResult, recovered
    )
    snapshot = await project_snapshot(database, project.id)
    assert snapshot["cost_summary"]["actual_provider_reported_components"] == "0.05"
    assert len([e for e in snapshot["audit_events"] if e["event"] == "agent_failed_usage"]) == 1
