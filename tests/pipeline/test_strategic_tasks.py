"""Strategic task attempts run as pipeline investigations inside the strategic run.

A real strategic run (LangGraph graph, scheduler, budgets, review gate, export)
drives the tasks. Only the model, search and fetch boundaries are fakes.
"""

from __future__ import annotations

import json
import uuid
from collections import Counter
from decimal import Decimal
from pathlib import Path

import pytest
from pipeline_fakes import FakeWeb, ScriptedModel, html
from pipeline_harness import handlers, profile
from sqlalchemy import func, select

from research_engine.acquisition_config import AcquisitionScope, SourcePermission
from research_engine.config import Configuration, Settings
from research_engine.db.models import (
    AgentExecution,
    Artifact,
    Claim,
    Evidence,
    HumanReview,
    ResearchBudget,
    ResearchProject,
    ResearchRun,
    ResearchTask,
    UsageRecord,
)
from research_engine.db.session import Database
from research_engine.pipeline.errors import ProviderError
from research_engine.project_config import ProjectResearchConfig
from research_engine.providers.openai import StructuredProvider
from research_engine.services.research_exports import export_research_run
from research_engine.services.reviews import resolve_review
from research_engine.services.tasks import TaskRepository
from research_engine.workflow.engine import Engine
from research_engine.workflow.investigation import task_brief

HOST = "fixture.example.org"
ALPHA = f"https://{HOST}/alpha"
BETA = f"https://{HOST}/beta"


def configuration() -> Configuration:
    config = Configuration()
    config.workflow.research_only = True
    config.limits.max_waves = 1
    config.limits.max_seconds = 600
    config.research.timeout = 120
    config.acquisition.scope = AcquisitionScope(languages=["en"], jurisdictions=["Fixture"])
    config.acquisition.permissions = [
        SourcePermission(
            domain=HOST,
            full_document=True,
            authority="primary",
            independence_group="owned-fictional-original",
            permission_basis="Authored for an isolated offline test only",
        )
    ]
    config.models = {"fixture": profile()}
    config.agents = {"verifier": "fixture"}
    acquisition = config.acquisition
    acquisition.planner_profile = acquisition.extractor_profile = "fixture"
    acquisition.coverage_profile = acquisition.writer_profile = "fixture"
    return config


def web() -> FakeWeb:
    return FakeWeb(
        pages={
            ALPHA: html("Alpha", "The fictional Alpha interval is 12 fixture days."),
            BETA: html("Beta", "The fictional Beta interval is 30 fixture days."),
        },
        results_by_term={"alpha": [ALPHA], "beta": [BETA]},
    )


def engine(
    database: Database, settings: Settings, config: Configuration, model: ScriptedModel, w: FakeWeb
) -> Engine:
    instance = Engine(database, settings, config, StructuredProvider(config, settings.prompt_dir))
    instance.investigation_ports = lambda brief, profiles: (model, w, w)
    return instance


def scripted() -> ScriptedModel:
    def plan(request):  # type: ignore[no-untyped-def]
        term = "alpha" if "Alpha" in request["question"] else "beta"
        return handlers()["planner"](request).model_copy(
            update={
                "queries": [
                    q.model_copy(update={"text": f"fictional {term} interval"})
                    for q in handlers()["planner"](request).queries
                ]
            }
        )

    return ScriptedModel(handlers(planner=plan))


async def add_tasks(database: Database, project: ResearchProject) -> list[ResearchTask]:
    async with database.transaction() as session:
        repo = TaskRepository(session, project.id)
        alpha, _ = await repo.add(
            "OFFLINE FIXTURE: establish the fictional Alpha interval",
            completion_criteria="State the fictional Alpha interval from a retained original",
        )
        beta, _ = await repo.add(
            "OFFLINE FIXTURE: establish the fictional Beta interval",
            completion_criteria="State the fictional Beta interval from a retained original",
        )
    return [alpha, beta]


async def test_strategic_tasks_run_through_the_pipeline_and_keep_their_contract(
    database, project, settings, tmp_path
):
    config, model, w = configuration(), scripted(), web()
    tasks = await add_tasks(database, project)
    first = engine(database, settings, config, model, w)
    run = await first.create_run(project.id)
    result = await first.invoke(run.id)
    assert result.get("__interrupt__")  # The ordinary research review gate.

    async with database.transaction() as session:
        runs = list(
            await session.scalars(select(ResearchRun).where(ResearchRun.project_id == project.id))
        )
        assert [r.id for r in runs] == [run.id] and runs[0].status != "cancelled"
        stored = list(
            await session.scalars(select(ResearchTask).where(ResearchTask.project_id == project.id))
        )
        # No task per criterion: claims belong to the strategic tasks themselves.
        assert {t.id for t in stored} == {t.id for t in tasks}
        for task in stored:
            assert task.status == "completed", task.error
            coverage = task.provenance["acquisition_coverage"]
            assert coverage["complete"] and coverage["requirements"][0]["satisfied"]
            assert task.provenance["quality_classification"] == "complete_research_coverage"
            record = task.provenance["investigation"]
            assert record["attempt"] == task.attempt_count and record["outcome"]["stop"]
            brief = task.provenance["effective_research_brief"]
            assert brief["question"] == task.text
            assert brief["limits"]["max_usd"] == task.provenance["reservation"]
            evidence = list(
                await session.scalars(
                    select(Evidence)
                    .join(Claim, Evidence.claim_id == Claim.id)
                    .where(Claim.task_id == task.id, Evidence.verification_status == "verified")
                )
            )
            assert evidence and task.provenance["evidence_ids"]
            executions = list(
                await session.scalars(
                    select(AgentExecution).where(AgentExecution.task_id == task.id)
                )
            )
            assert executions and all(
                e.run_id == run.id and e.output["investigation"] == record["id"] for e in executions
            )
            reports = list(
                await session.scalars(
                    select(Artifact).where(
                        Artifact.task_id == task.id, Artifact.kind == "acquisition_outcome"
                    )
                )
            )
            payload = json.loads(
                first.artifacts.read(project.id, reports[-1].location, reports[-1].content_hash)
            )
            interval = "12" if "Alpha" in task.text else "30"
            assert f"{interval} fixture days" in payload["report"]

        # Spend is counted once: dispatch rows carry the cost, closing rows cost nothing,
        # and the budgets book exactly the dispatch cost with no reservation left.
        usage = list(await session.scalars(select(UsageRecord).where(UsageRecord.run_id == run.id)))
        closing = [u for u in usage if u.provider == "pipeline"]
        assert len(closing) == 2 and all(u.cost == 0 for u in closing)
        dispatched = sum((u.cost for u in usage), Decimal(0))
        assert dispatched > 0
        budgets = {
            b.scope: b
            for b in await session.scalars(
                select(ResearchBudget).where(
                    ResearchBudget.project_id == project.id, ResearchBudget.scope != "task"
                )
            )
        }
        assert all(b.reserved == 0 for b in budgets.values())
        assert budgets["run"].spent == dispatched
        reviews = list(
            await session.scalars(
                select(HumanReview).where(
                    HumanReview.run_id == run.id, HumanReview.status == "pending"
                )
            )
        )
    assert {"fictional alpha interval", "fictional beta interval"} <= {s for s, _ in w.searches}

    calls = (Counter(r for r, _ in model.calls), len(w.searches), len(w.fetches))
    for review in reviews:
        await resolve_review(
            database, review.id, "approved", note="Offline fixture only", actor="offline-test"
        )
    await engine(database, settings, config, model, w).invoke(run.id, resume=True)
    assert calls == (Counter(r for r, _ in model.calls), len(w.searches), len(w.fetches))

    root = Path(await export_research_run(database, settings, run.id, tmp_path / "export"))
    report = (root / "research/research-report.md").read_text()
    assert "12 fixture days" in report and "30 fixture days" in report


async def test_historical_runs_are_not_resumed(database, project, settings):
    config = configuration()
    async with database.transaction() as session:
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
    model, w = scripted(), web()
    with pytest.raises(ValueError, match="[Hh]istorical"):
        await engine(database, settings, config, model, w).invoke(old.id, resume=True)
    assert not model.calls and not w.searches


async def test_provider_refusal_blocks_the_task_as_a_technical_failure(database, project, settings):
    config, model = configuration(), scripted()
    w = web()
    w.search_always_fails = ProviderError("HTTP 401", retryable=False, status=401)
    async with database.transaction() as session:
        task, _ = await TaskRepository(session, project.id).add(
            "OFFLINE FIXTURE: establish the fictional Alpha interval",
            completion_criteria="State the fictional Alpha interval from a retained original",
        )
    first = engine(database, settings, config, model, w)
    run = await first.create_run(project.id)
    await first.invoke(run.id)
    async with database.transaction() as session:
        stored = await session.get(ResearchTask, task.id)
        assert stored is not None and stored.status == "blocked"
        assert stored.provenance["failure"]["technical_execution_failure"] is True
        refreshed = await session.get(ResearchRun, run.id)
        assert refreshed is not None
        # The wave records the technical failure; the review gate then holds the run.
        assert refreshed.provenance["technical_failure"]["task_ids"] == [str(task.id)]
        reserved = await session.scalar(
            select(func.sum(ResearchBudget.reserved)).where(ResearchBudget.project_id == project.id)
        )
        assert reserved == 0


def test_task_brief_takes_requirements_scope_and_reviewed_permissions():
    config = configuration()
    config.acquisition.scope.restricted_domains = ["blocked.example.org"]
    pc = ProjectResearchConfig.model_validate(
        {
            "acquisition_scope": {"languages": ["hu", "en"], "jurisdictions": ["Hungary"]},
            "acquisition_permissions": [
                {
                    "domain": "ksh.hu",
                    "full_document": True,
                    "authority": "primary",
                    "independence_group": "ksh",
                    "permission_basis": "Reviewed fixture",
                }
            ],
        }
    )
    task = ResearchTask(
        project_id=uuid.uuid4(),
        text="Which yields are published?",
        canonical_key="k",
        completion_criteria="Overall answer",
        provenance={"evidence_requirements": ["Wheat yields", "Maize yields"]},
    )
    brief, profiles = task_brief(config, pc, task, Decimal("0.75"))
    assert [(c.criterion_id, c.text) for c in brief.criteria] == [
        ("req-1", "Wheat yields"),
        ("req-2", "Maize yields"),
    ]
    assert brief.required_languages == ("hu", "en") and brief.jurisdiction == "Hungary"
    assert [r.domain for r in brief.source_policy.rules] == ["ksh.hu"]
    assert brief.source_policy.denied_hosts == frozenset({"blocked.example.org"})
    assert brief.limits.max_usd == Decimal("0.75")
    assert set(profiles) == {"planner", "extractor", "verifier", "assessor", "writer"}
