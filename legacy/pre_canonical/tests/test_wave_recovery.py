from __future__ import annotations

import asyncio
import json
import uuid
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from research_engine.agents.schemas import StrategicPlan, TaskChange, TaskProposal
from research_engine.config import load_configuration
from research_engine.db.models import (
    AgentExecution,
    HumanReview,
    InvestigationPlan,
    ResearchBudget,
    ResearchRun,
    ResearchTaskDependency,
    TaskRevision,
)
from research_engine.services.recovery import submit_repair
from research_engine.services.reviews import resolve_review
from research_engine.services.tasks import TaskRepository, valid_actions
from research_engine.workers.base import ResearchRequest, WorkerResult
from research_engine.workers.diagnostics import (
    WorkerFailure,
    WorkerJournal,
    instrument_researcher,
    instrument_tavily,
    meaningful_context,
    normalize_curation,
)
from research_engine.workers.gpt_researcher import GPTResearcherWorker
from research_engine.workers.synthetic import SyntheticAgents, SyntheticWorker
from research_engine.workflow.engine import Engine


def test_blank_context_and_curator_schema_regression():
    blank = "Title: \nContent: \nSource: \n\n" * 10
    assert not meaningful_context([blank])
    original = "Retrieved independently: source passage and URL"
    for malformed in ([{}] * 10, [{"title": "Only a title"}], [], None, blank):
        assert normalize_curation(malformed, original) == (original, True)
    normalized, fallback = normalize_curation(
        [{"title": "Original", "raw_content": "Original passage", "url": "https://example.com"}],
        original,
    )
    assert not fallback
    assert normalized == [
        {"Title": "Original", "Content": "Original passage", "Source": "https://example.com"}
    ]


async def test_curation_fetch_filter_checkpoints(tmp_path):
    journal = WorkerJournal(tmp_path / "progress.json")

    async def browse(urls):
        return [{"url": urls[0], "raw_content": "Original page content"}]

    async def curate(context):
        return [{"url": "https://example.com", "content": "Original page content"}]

    async def context(*args, **kwargs):
        return "Original page content"

    child = SimpleNamespace(
        scraper_manager=SimpleNamespace(browse_urls=browse),
        source_curator=SimpleNamespace(curate_sources=curate),
        context_manager=SimpleNamespace(get_similar_content_by_query=context),
    )
    instrument_researcher(child, journal)
    await child.scraper_manager.browse_urls(["https://example.com"])
    await child.context_manager.get_similar_content_by_query("query")
    result = await child.source_curator.curate_sources("Original page content")
    assert result[0]["Content"] == "Original page content"
    assert journal.classify("hybrid") is None
    recovered = WorkerResult.model_validate_json((tmp_path / "progress.json").read_text())
    assert recovered.diagnostics["external_fetches"] == 1
    assert meaningful_context(recovered.context)
    assert "Original page content" not in json.dumps(
        recovered.diagnostics
    )  # no full originals by default


def test_journal_redaction_and_missing_external_evidence(tmp_path, monkeypatch):
    monkeypatch.setenv("TAVILY_API_KEY", "test-super-secret")
    journal = WorkerJournal(tmp_path / "progress.json")
    journal.result.context = ["Imported local background"]
    journal.event("search_failed", error_type="HTTPError", query="test-super-secret")
    assert journal.classify("hybrid") == "search_failed"
    assert journal.classify("local") is None
    assert "test-super-secret" not in journal.path.read_text()
    assert journal.path.stat().st_mode & 0o777 == 0o600


def test_tavily_request_results_and_suppressed_errors_are_observable(tmp_path, monkeypatch):
    from gpt_researcher.document import DocumentLoader
    from gpt_researcher.retrievers.tavily.tavily_search import TavilySearch

    # Restore process-local wrappers after this unpaid test.
    monkeypatch.setattr(DocumentLoader, "load", DocumentLoader.load)
    monkeypatch.setattr(
        TavilySearch,
        "_search",
        lambda self, query, **kw: {
            "results": [
                {"url": "https://example.com", "title": "Fixture", "content": "Search excerpt"}
            ]
        },
    )
    monkeypatch.setenv("TAVILY_API_KEY", "fixture-unused")
    journal = WorkerJournal(tmp_path / "progress.json")
    instrument_tavily(journal)
    result = TavilySearch("site:example.com test").search()
    assert result[0]["href"] == "https://example.com"
    events = journal.result.diagnostics["events"]
    assert events[0]["query"] == "test"
    assert events[0]["parameters"]["include_domains"] == ["example.com"]
    assert events[1]["results"][0]["content"] == "Search excerpt"


async def test_worker_timeout_preserves_progress_and_partial_usage(tmp_path, monkeypatch):
    import research_engine.workers.gpt_researcher as module

    config = load_configuration(Path("config"), "comprehensive")
    config.research.timeout = 1
    monkeypatch.setenv("OPENAI_API_KEY", "unused-test-key")
    monkeypatch.setenv("TAVILY_API_KEY", "unused-search-key")
    monkeypatch.setattr(module, "Settings", lambda: SimpleNamespace(artifact_dir=tmp_path))

    class Process:
        returncode = None
        pid = 123456

        async def wait(self):
            if self.returncode is None:
                await asyncio.sleep(100)

    process = Process()

    async def spawn(*args, **kwargs):
        payload = json.loads(await asyncio.to_thread(Path(args[-2]).read_text))
        journal = WorkerJournal(Path(payload["progress_path"]))
        journal.phase("report")
        journal.result.context = ["Partial retrieved content"]
        journal.result.usage = {"accounted_cost": 0.25, "worker_total_cost_complete": False}
        journal.result.estimated_cost = 0.25
        journal.source({"url": "https://example.com", "raw_content": "Partial original"})
        return process

    def kill(*args):
        process.returncode = -9

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(module.os, "killpg", kill)
    with pytest.raises(WorkerFailure) as caught:
        await GPTResearcherWorker(config).research(
            ResearchRequest(task_id=str(uuid.uuid4()), query="fixture", remaining_seconds=0.01)
        )
    error = caught.value
    assert error.failure_diagnostics["category"] == "active_execution_limit"
    assert error.failure_diagnostics["stage"] == "report"
    assert error.partial_result.sources[0].url == "https://example.com"
    assert error.usage_metadata["estimated_cost"] == 0.25
    assert await asyncio.to_thread(
        Path(error.partial_result.diagnostics["progress_location"]).exists
    )


def test_prioritisation_and_opt_in_timeout_configuration():
    with pytest.raises(ValidationError):
        TaskProposal(
            text="A question",
            reason="test",
            priority=90,
            information_value=3,
            completion_criteria="evidence",
        )
    config = load_configuration(Path("config"), "comprehensive")
    assert config.research.timeout == 1800 and config.limits.max_seconds == 7200
    assert config.limits.max_cost == 25 and config.limits.task_cost == 10
    assert config.models["sol_worker"].model == "gpt-6.2-sol"
    assert config.models["sol_worker"].reasoning_effort == "high"
    assert config.models["sol_worker"].timeout == 600
    assert config.models["sol_worker"].retries == 0
    assert "defer" in valid_actions("failed") and "dependencies" not in valid_actions("failed")


async def test_failed_deferral_alias_dependencies_and_retry_preserve_history(
    database, project, config
):
    async with database.transaction() as session:
        repo = TaskRepository(session, project.id)
        original, _ = await repo.add(
            "Investigate original technical question",
            completion_criteria="Preserve all evidence requirements",
        )
        original.status, original.error, original.attempt_count = "failed", "TimeoutError", 1
        original.provenance = {
            "evidence_requirements": ["Original independent sources"],
            "requires_recovery": True,
        }
        dependent, _ = await repo.add("Dependent technical question")
        await repo.depend(dependent.id, original.id)
        replacement = await repo.retry(original.id, "Retry after retrieval repair", Decimal("10"))
        assert (
            original.status == "failed"
            and original.attempt_count == 1
            and original.error == "TimeoutError"
        )
        assert replacement.question_id == original.question_id and replacement.id != original.id
        assert replacement.completion_criteria == original.completion_criteria
        assert replacement.provenance["evidence_requirements"] == ["Original independent sources"]
        assert replacement.provenance["retry_of"] == str(original.id)
        assert not replacement.provenance.get("requires_recovery")
        prerequisite = await session.scalar(
            select(ResearchTaskDependency.prerequisite_id).where(
                ResearchTaskDependency.task_id == dependent.id
            )
        )
        assert prerequisite == replacement.id
        assert list(
            await session.scalars(select(TaskRevision).where(TaskRevision.project_id == project.id))
        )


async def test_repair_validate_submit_and_review_without_business_approval(
    database, project, config, settings
):
    engine = Engine(database, settings, config, SyntheticWorker(), SyntheticAgents())
    created_run = await engine.create_run(project.id, mode="synthetic")
    run_id = created_run.id
    async with database.transaction() as session:
        repo = TaskRepository(session, project.id)
        failed, _ = await repo.add("Failed original question")
        failed.status = "failed"
        pending, _ = await repo.add("Existing pending task")
        run = await session.get(ResearchRun, run_id)
        run.status = "review"
        rejected = InvestigationPlan(
            project_id=project.id,
            run_id=run_id,
            event_key="bad",
            stage="wave",
            version=1,
            status="rejected",
            payload={},
            context={},
            applied_changes={"validation_error": "old failure"},
        )
        session.add(rejected)
        await session.flush()
        review = HumanReview(
            project_id=project.id,
            run_id=run_id,
            review_key="invalid",
            reason="invalid",
            context={"rejected_plan_id": str(rejected.id)},
        )
        session.add(review)
        proposal = StrategicPlan(
            strategy="Recover unresolved original research",
            rationale="Technical fix",
            task_changes=[
                TaskChange(
                    task_id=str(failed.id), action="defer", rationale="Replace unresolved execution"
                )
            ],
            questions=[
                {
                    "key": "replacement",
                    "text": "Replacement question about original issue",
                    "reason": "Decompose unresolved issue",
                    "priority": 90,
                    "information_value": 0.9,
                    "completion_criteria": "Independent sources",
                }
            ],
        )
        proposal.task_changes.append(
            TaskChange(
                task_id=str(pending.id),
                action="dependencies",
                depends_on=["replacement"],
                rationale="Wait for new coverage",
            )
        )
        rejected_id, failed_id = rejected.id, failed.id
    report = await submit_repair(
        database, rejected_id, proposal.model_dump(), "Inspect technical repair", validate_only=True
    )
    assert report["valid"] and not report["applied"]
    async with database.transaction() as session:
        assert (await TaskRepository(session, project.id).get(failed_id)).status == "failed"
    report = await submit_repair(
        database, rejected_id, proposal.model_dump(), "Submit technical repair"
    )
    async with database.transaction() as session:
        old = await session.get(InvestigationPlan, rejected_id)
        assert old.status == "rejected" and old.applied_changes["validation_error"] == "old failure"
        replacement = await session.get(InvestigationPlan, uuid.UUID(report["plan_id"]))
        assert replacement.status == "proposed"
        assert (await TaskRepository(session, project.id).get(failed_id)).status == "failed"
    await resolve_review(
        database, uuid.UUID(report["review_id"]), "approved", note="Synthetic technical test only"
    )
    async with database.transaction() as session:
        assert (await TaskRepository(session, project.id).get(failed_id)).status == "deferred"


async def test_partial_worker_failure_archives_diagnostics_and_blocks_replay(
    database, project, config, settings
):
    class FailedWorker:
        async def research(self, request):
            raise WorkerFailure(
                "no_external_evidence",
                WorkerResult(
                    report="Unverified partial narrative",
                    status="partial",
                    estimated_cost=0.25,
                    diagnostics={"stage": "retrieval_validation"},
                    usage={"accounted_cost": 0.25},
                ),
            )

    engine = Engine(database, settings, config, FailedWorker(), SyntheticAgents())
    async with database.transaction() as session:
        task, _ = await TaskRepository(session, project.id).add("Test missing external evidence")
    created_run = await engine.create_run(project.id, mode="synthetic")
    run_id = created_run.id
    await engine.invoke(run_id)
    async with database.transaction() as session:
        restored = await TaskRepository(session, project.id).get(task.id)
        assert restored.status == "blocked" and restored.provenance["requires_recovery"]
        execution = await session.scalar(
            select(AgentExecution).where(
                AgentExecution.run_id == run_id, AgentExecution.agent == "researcher"
            )
        )
        assert execution.output["partial"] and execution.output["unverified"]
        assert execution.provenance["estimated_cost"] == 0.25
        assert not execution.provenance["usage_complete"]
        budgets = list(
            await session.scalars(
                select(ResearchBudget).where(ResearchBudget.project_id == project.id)
            )
        )
        assert all(b.reserved == 0 for b in budgets)


def test_actual_estimates_and_allocation_are_distinct():
    from research_engine.services.expenditure import receipt_components

    metadata = {
        "usage_receipts": [
            {"actual_cost": 0.2, "estimated_cost": 0.19},
            {"actual_cost": None, "estimated_cost": 0.3},
        ]
    }
    assert receipt_components(metadata) == pytest.approx((0.2, 0.3))
    assert receipt_components({}) == (
        0,
        0,
    )  # a subtotal only; unknown state is tracked independently


async def test_recovery_configuration_and_budget_preserve_ledgers(database, project, settings):
    from research_engine.services.recovery import configure_recovery, set_budget

    config = load_configuration(Path("config"), "balanced")
    engine = Engine(database, settings, config, SyntheticWorker(), SyntheticAgents())
    run = await engine.create_run(project.id, mode="synthetic")
    async with database.transaction() as session:
        recorded = await session.get(ResearchRun, run.id)
        recorded.status = "review"
        budget = await session.scalar(
            select(ResearchBudget).where(
                ResearchBudget.project_id == project.id, ResearchBudget.scope == "project"
            )
        )
        budget.spent = Decimal("22.28325")
    await configure_recovery(
        database,
        run.id,
        load_configuration(Path("config"), "comprehensive"),
        "Synthetic technical recovery test",
    )
    with pytest.raises(ValueError, match="approve-increase"):
        await set_budget(database, run.id, "project", 50, "Synthetic test", False)
    await set_budget(database, run.id, "project", 50, "Explicit synthetic test approval", True)
    async with database.transaction() as session:
        budget = await session.scalar(
            select(ResearchBudget).where(
                ResearchBudget.project_id == project.id, ResearchBudget.scope == "project"
            )
        )
        assert budget.spent == Decimal("22.283250") and budget.reserved == 0 and budget.limit == 50
        recorded = await session.get(ResearchRun, run.id)
        assert recorded.settings["limits"]["max_cost"] == 25
        assert recorded.settings["limits"]["max_seconds"] == 7200


async def test_no_external_retrieval_prevents_report_generation(tmp_path, monkeypatch):
    import sys
    from types import ModuleType

    from research_engine.workers.configuration import build_worker_configuration, worker_profiles
    from research_engine.workers.subprocess_entry import main

    config = load_configuration(Path("config"), "comprehensive")

    class FakeResearcher:
        def __init__(self, **kwargs):
            self.cfg = SimpleNamespace(llm_kwargs={})

        async def conduct_research(self):
            return ["Unverified local background only"]

        async def write_report(self):
            pytest.fail("A paid report must not be generated without external evidence")

    package = ModuleType("gpt_researcher")
    package.GPTResearcher = FakeResearcher
    retrievers = ModuleType("gpt_researcher.retrievers.utils")
    retrievers.get_all_retriever_names = lambda: ["tavily"]
    monkeypatch.setitem(sys.modules, "gpt_researcher", package)
    monkeypatch.setitem(sys.modules, "gpt_researcher.retrievers.utils", retrievers)
    payload = {
        "request": {"query": "Unpaid fixture", "documents": []},
        "research": config.research.model_dump(mode="json"),
        "search": config.search.model_dump(),
        "profile": config.models["sol_worker"].model_dump(),
        "profiles": {k: v.model_dump() for k, v in worker_profiles(config).items()},
        "worker_config": build_worker_configuration(config),
        "embedding": None,
    }
    input_path, output_path = tmp_path / "input.json", tmp_path / "output.json"
    await asyncio.to_thread(input_path.write_text, json.dumps(payload))
    await main(str(input_path), str(output_path))
    result = WorkerResult.model_validate_json(await asyncio.to_thread(output_path.read_text))
    assert result.status == "failed"
    assert result.diagnostics["failure_category"] == "no_external_evidence"
    assert result.context == ["Unverified local background only"]
    assert not result.report


def test_tavily_swallowed_failure_has_diagnostics(tmp_path, monkeypatch):
    from gpt_researcher.document import DocumentLoader
    from gpt_researcher.retrievers.tavily.tavily_search import TavilySearch

    monkeypatch.setattr(DocumentLoader, "load", DocumentLoader.load)
    monkeypatch.setenv("TAVILY_API_KEY", "fixture-unused-key")

    def fail(*args, **kwargs):
        raise TimeoutError("Simulated provider timeout")

    monkeypatch.setattr(TavilySearch, "_search", fail)
    journal = WorkerJournal(tmp_path / "progress.json")
    instrument_tavily(journal)
    assert TavilySearch("test query").search() == []
    assert journal.classify("hybrid") == "search_failed"
    assert journal.result.diagnostics["events"][-1]["error_type"] == "TimeoutError"


async def test_partial_coverage_gap_does_not_spawn_redundant_followups(
    database, project, config, settings
):
    from research_engine.agents.schemas import Critique, ResearchGap

    class GapAgents(SyntheticAgents):
        async def generate(self, role, context, schema):
            result, metadata = await super().generate(role, context, schema)
            if schema is Critique:
                result.gaps = [
                    ResearchGap(
                        kind="incomplete_coverage",
                        text="Retry original question before adding duplicate investigations",
                        retry_original=True,
                    )
                ]
            return result, metadata

    config.limits.max_waves = 1
    engine = Engine(database, settings, config, SyntheticWorker(), GapAgents())
    async with database.transaction() as session:
        original, _ = await TaskRepository(session, project.id).add(
            "Check partial coverage with original evidence"
        )
    run = await engine.create_run(project.id, mode="synthetic")
    await engine.invoke(run.id)
    async with database.transaction() as session:
        tasks = await TaskRepository(session, project.id).list()
        assert len(tasks) == 1
        assert tasks[0].id == original.id
        assert tasks[0].provenance["quality_classification"] == "incomplete_coverage"
        assert tasks[0].provenance["requires_recovery"]
        assert tasks[0].provenance["evidence_ids"]  # even when some real fixture evidence verifies
