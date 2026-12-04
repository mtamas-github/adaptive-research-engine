"""Strategic research tasks run as pipeline investigations (Phase 6).

The strategic graph keeps its planning, scheduling, gate and synthesis. Each
selected task attempt becomes one pipeline investigation inside the strategic
run (``pipeline.repository.Scope``):

- the brief comes from the task (question, evidence requirements) and the run's
  configuration (languages, jurisdictions, reviewed permissions, known originals);
- the USD ceiling is the attempt's reservation and the time ceiling is the
  configured research timeout, so the scheduler's limits still hold;
- the result is returned in the shape the graph already consumes (completion,
  coverage, technical failure) and the report is saved as the task's
  ``acquisition_outcome`` artifact, which exports read;
- spend is booked once: the pipeline writes one usage row per dispatch, and the
  closing settlement releases the reservation and books that spend on the budgets.

Investigations of one project run one at a time: the pipeline's extraction and
verification queues are project-wide.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, replace
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from research_engine.acquisition_config import AcquisitionScope
from research_engine.config import Configuration, ModelProfile
from research_engine.db.models import AgentExecution, Artifact, ResearchTask, UsageRecord
from research_engine.db.session import Database
from research_engine.pipeline.boundary import FetchPort, ModelPort, Role, SearchPort
from research_engine.pipeline.brief import Brief, Criterion, Limits
from research_engine.pipeline.errors import ConfigError
from research_engine.pipeline.ledger import Totals
from research_engine.pipeline.loop import Deps, run
from research_engine.pipeline.outcome import CriterionStatus, RunOutcome, StopReason
from research_engine.pipeline.policy import policy_from_config
from research_engine.pipeline.repository import INVESTIGATION, RunState, Scope, charge_interrupted
from research_engine.project_config import ProjectResearchConfig
from research_engine.services.budgets import BudgetManager
from research_engine.services.documents import DocumentStore

Ports = tuple[ModelPort, SearchPort, FetchPort]
PortFactory = Callable[[Brief, Mapping[Role, ModelProfile]], Ports]
REPORT_DISPATCHES = 8


@dataclass(frozen=True)
class TaskOutcome:
    """What the strategic graph reads from a finished task investigation."""

    complete: bool
    coverage: dict[str, Any]
    technical_failure: bool
    report: str


def effective_scope(config: Configuration, pc: ProjectResearchConfig) -> AcquisitionScope:
    """Project scope fields override the configured ones when they are set."""
    scope = config.acquisition.scope.model_dump()
    scope.update({k: v for k, v in pc.acquisition_scope.model_dump().items() if v})
    return AcquisitionScope.model_validate(scope)


def task_brief(
    config: Configuration,
    pc: ProjectResearchConfig,
    task: ResearchTask,
    reservation: Decimal,
) -> tuple[Brief, dict[Role, ModelProfile]]:
    scope = effective_scope(config, pc)
    acquisition = config.acquisition.model_copy(
        update={"permissions": pc.acquisition_permissions or config.acquisition.permissions}
    )
    denied = frozenset(d.lower() for d in scope.restricted_domains)
    requirements = task.provenance.get("evidence_requirements") or [task.completion_criteria]
    calls = max(2, acquisition.max_model_calls)
    brief = Brief(
        project_id=task.project_id,
        question=task.text,
        criteria=tuple(Criterion(f"req-{i}", text) for i, text in enumerate(requirements, 1)),
        required_languages=tuple(pc.methodology.required_search_languages or scope.languages),
        jurisdiction=", ".join(scope.jurisdictions) or None,
        source_policy=policy_from_config(acquisition, denied),
        limits=Limits(
            max_usd=reservation,
            max_active_seconds=float(config.research.timeout),
            max_rounds=acquisition.max_rounds,
            max_model_dispatches=calls,
            max_searches=acquisition.max_queries,
            max_fetches=acquisition.max_fetch_attempts,
            report_dispatches=min(REPORT_DISPATCHES, calls - 1),
            queries_per_round=acquisition.queries_per_round,
        ),
        known_urls=tuple(dict.fromkeys([*config.research.source_urls, *scope.known_original_urls])),
    )
    return brief, role_profiles(config)


def brief_record(brief: Brief) -> dict[str, Any]:
    """The brief as recorded on the task (``effective_research_brief``)."""
    value = json.loads(json.dumps(asdict(brief), default=_plain))
    return {**value, "fingerprint": brief.fingerprint()}


def _plain(value: object) -> object:
    return sorted(value) if isinstance(value, frozenset) else str(value)


def role_profiles(config: Configuration) -> dict[Role, ModelProfile]:
    names: dict[Role, str] = {
        "planner": config.acquisition.planner_profile,
        "extractor": config.acquisition.extractor_profile,
        "verifier": config.agents.get("verifier", ""),
        "assessor": config.acquisition.coverage_profile,
        "writer": config.acquisition.writer_profile,
    }
    missing = sorted(role for role, name in names.items() if name not in config.models)
    if missing:
        raise ConfigError(f"No configured model profile for these roles: {missing}")
    return {role: config.models[name] for role, name in names.items()}


def live_ports(config: Configuration) -> PortFactory:
    def build(brief: Brief, profiles: Mapping[Role, ModelProfile]) -> Ports:
        from research_engine.pipeline.adapters import OpenAIModel, SafeFetch, TavilySearch

        return (
            OpenAIModel(profiles),
            TavilySearch(
                config.search.api_key_env,
                depth=config.acquisition.search_depth,
                max_results=config.acquisition.results_per_query,
                preferred_domains=tuple(config.acquisition.scope.preferred_domains),
            ),
            SafeFetch(brief.source_policy),
        )

    return build


class Investigations:
    """Runs task attempts through the pipeline, one at a time per project."""

    def __init__(self, db: Database, storage: DocumentStore, artifacts: DocumentStore) -> None:
        self.db, self.storage, self.artifacts = db, storage, artifacts
        self.locks: dict[uuid.UUID, asyncio.Lock] = {}

    async def run(
        self,
        brief: Brief,
        profiles: Mapping[Role, ModelProfile],
        ports: Ports,
        scope: Scope,
        search_usd_per_credit: float,
    ) -> TaskOutcome:
        model, search, fetch = ports
        deps = Deps(
            db=self.db,
            storage_dir=self.storage.root,
            profiles=profiles,
            model=model,
            search=search,
            fetch=fetch,
            search_usd_per_credit=search_usd_per_credit,
        )
        async with self.locks.setdefault(brief.project_id, asyncio.Lock()):
            outcome = await run(brief, deps, scope=scope)
        async with self.db.transaction() as session:
            task = await session.get(ResearchTask, scope.task_id)
            assert task is not None
            investigation = str(task.provenance[INVESTIGATION]["id"])
        found = coverage(outcome, scope, investigation)
        result = TaskOutcome(
            complete=found["complete"],
            coverage=found,
            technical_failure=outcome.stop is StopReason.PROVIDER_UNAVAILABLE,
            report=outcome.report_markdown,
        )
        await self.save_report(brief.project_id, scope, result)
        return result

    async def save_report(self, project_id: uuid.UUID, scope: Scope, result: TaskOutcome) -> None:
        """Save the report as the task's ``acquisition_outcome`` artifact, once."""
        raw = json.dumps(
            {
                "report": result.report,
                "coverage": result.coverage,
                "run_id": str(scope.run_id),
                "task_id": str(scope.task_id),
            },
            ensure_ascii=False,
            sort_keys=True,
        ).encode()
        content_hash, location = self.artifacts.put(project_id, raw)
        async with self.db.transaction() as session:
            if await session.scalar(
                select(Artifact.id).where(
                    Artifact.project_id == project_id,
                    Artifact.run_id == scope.run_id,
                    Artifact.task_id == scope.task_id,
                    Artifact.kind == "acquisition_outcome",
                    Artifact.content_hash == content_hash,
                )
            ):
                return
            session.add(
                Artifact(
                    project_id=project_id,
                    run_id=scope.run_id,
                    task_id=scope.task_id,
                    kind="acquisition_outcome",
                    content_hash=content_hash,
                    location=location,
                    provenance={
                        "authoritative_evidence": False,
                        "classification": "pipeline_report",
                        INVESTIGATION: result.coverage["pipeline"]["investigation"],
                    },
                )
            )


def coverage(outcome: RunOutcome, scope: Scope, investigation: str) -> dict[str, Any]:
    """The pipeline outcome in the coverage shape strategic consumers read.

    Complete means every criterion is answered on current evidence and no
    integrity review is open.
    """
    open_ = {c: s for c, s in outcome.criteria.items() if s.status is not CriterionStatus.ANSWERED}
    gaps = [f"{cid}: {gap}" for cid, s in outcome.criteria.items() for gap in s.gaps]
    gaps += [f"{cid}: {s.answer}" for cid, s in open_.items() if not s.gaps]
    if outcome.review_reason:
        gaps.append(outcome.review_reason)
    stale = any(s.stale for s in outcome.criteria.values())
    return {
        "complete": not open_ and not stale and outcome.review_reason is None,
        "stop_reason": outcome.stop.value,
        "requirements": [
            {
                "requirement_id": cid,
                "state": s.status.value,
                "satisfied": s.status is CriterionStatus.ANSWERED,
                "stale": s.stale,
                "provisional_answer": s.answer,
                "supporting_evidence_ids": [str(i) for i in s.evidence_ids],
                "gaps": list(s.gaps),
            }
            for cid, s in outcome.criteria.items()
        ],
        "gaps": gaps,
        "pipeline": {
            "run_id": str(outcome.run_id),
            "task_id": str(scope.task_id),
            "attempt": scope.attempt,
            "investigation": investigation,
            "report_kind": outcome.report.value,
            "rounds": outcome.rounds,
            "searches": outcome.searches,
            "fetches": outcome.fetches,
            "documents": outcome.documents,
            "verified_links": outcome.verified_links,
            "spend_usd": str(outcome.spend_usd),
            "charged_exposure_usd": str(outcome.charged_exposure_usd),
        },
    }


async def settle_investigation(
    session: AsyncSession,
    project_id: uuid.UUID,
    run_id: uuid.UUID,
    task: ResearchTask,
    attempt: int,
) -> None:
    """Release the attempt's reservation and book the investigation's spend.

    The pipeline already wrote one usage row per dispatch, so the closing row costs
    nothing; it names the dispatches it booked so they are never charged again.
    """
    record = task.provenance.get(INVESTIGATION) or {}
    investigation = record.get("id") if record.get("attempt") == attempt else None
    usage: list[UsageRecord] = []
    executions: list[AgentExecution] = []
    if investigation:
        # A dispatch left without a receipt is charged at its admission bound first.
        state = RunState(run_id, project_id, 0, 0.0, Totals(), task_id=task.id)
        await charge_interrupted(session, replace(state, investigation=investigation))
        usage = list(
            await session.scalars(
                select(UsageRecord).where(
                    UsageRecord.run_id == run_id,
                    UsageRecord.task_id == task.id,
                    UsageRecord.details[INVESTIGATION].astext == investigation,
                )
            )
        )
        executions = list(
            await session.scalars(
                select(AgentExecution).where(
                    AgentExecution.run_id == run_id,
                    AgentExecution.task_id == task.id,
                    AgentExecution.output[INVESTIGATION].astext == investigation,
                )
            )
        )
    spent = sum((u.cost for u in usage), Decimal(0))
    key = task.provenance.get("processing_settlement_key") or f"{task.id}:attempt:{attempt}"
    await BudgetManager(session, project_id).book(
        run_id,
        task.id,
        Decimal(str(task.provenance.get("reservation", task.estimated_cost))),
        spent,
        operation_key=key,
        details={
            INVESTIGATION: investigation,
            "booked_usd": str(spent),
            "booked_operation_keys": sorted(u.operation_key for u in usage),
            "charged_operation_keys": [f"{e.id}:retry:{e.retry_count}" for e in executions],
        },
    )
    task.provenance = {k: v for k, v in task.provenance.items() if k != "processing_settlement_key"}
