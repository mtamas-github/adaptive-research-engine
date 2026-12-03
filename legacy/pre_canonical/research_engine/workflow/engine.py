"""Small-ID LangGraph state; research records and external operation receipts live in SQL."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, TypedDict, cast

import structlog
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert

from research_engine.agents.schemas import (
    Critique,
    DecisionAnalysis,
    Extraction,
    StrategicPlan,
    Synthesis,
    Verification,
)
from research_engine.config import Configuration, Settings, config_snapshot
from research_engine.db.models import (
    AgentExecution,
    Artifact,
    AuditEvent,
    Claim,
    Contradiction,
    Decision,
    Evidence,
    HumanReview,
    InvestigationPlan,
    ResearchAssessment,
    ResearchBudget,
    ResearchObjective,
    ResearchProject,
    ResearchQuestion,
    ResearchRun,
    ResearchTask,
    Source,
)
from research_engine.db.session import Database
from research_engine.project_config import ProjectResearchConfig
from research_engine.providers.base import AgentProvider, T
from research_engine.providers.diagnostics import (
    ExecutionDeadlineError,
    OperationValidationError,
    failure_details,
)
from research_engine.providers.dispatch import observer
from research_engine.providers.openai import StructuredProvider, prompt_for, strict_schema
from research_engine.services.accounting import (
    combine,
    components_from_usage,
    cumulative_model_dispatches,
    execution_components,
    interrupted_components,
    reservation_estimate,
    scoped_configuration,
    search_components,
    task_components,
    unsettled_executions,
)
from research_engine.services.acquisition_resources import ResearchStageBudget
from research_engine.services.budgets import BudgetExhausted, BudgetManager
from research_engine.services.decisions import propose_decisions
from research_engine.services.document_text import normalize_text, reject_nul
from research_engine.services.documentation import (
    DocumentationService,
    enqueue_documentation,
    enqueue_wave_documentation,
    resolve_policy,
)
from research_engine.services.documents import DocumentStore
from research_engine.services.knowledge import passage_present, persist_extraction, persist_source
from research_engine.services.operation_exposure import bound_model_request
from research_engine.services.planning_context import bounded_context, knowledge_context
from research_engine.services.reporting import project_snapshot
from research_engine.services.retrieval import SafeRetriever, UnsafeURL, canonical_url, extract_text
from research_engine.services.runtime import ActiveRunClock, active_elapsed, assert_runtime_ready
from research_engine.services.strategy import apply_plan
from research_engine.services.tasks import TaskRepository, transition, valid_actions
from research_engine.workers.base import (
    ResearchRequest,
    ResearchWorker,
    RetrievedSource,
    WorkerResult,
)
from research_engine.workers.diagnostics import WorkerFailure, meaningful_context
from research_engine.workers.synthetic import SyntheticWorker

logger = structlog.get_logger()


class State(TypedDict):
    project_id: str
    run_id: str
    selected: list[str]
    route: str


class UncertainOperation(RuntimeError):
    """Process stopped after dispatch and before recording an external result."""


class Engine:
    def __init__(
        self,
        database: Database,
        settings: Settings,
        config: Configuration,
        worker: ResearchWorker,
        agents: AgentProvider,
    ) -> None:
        self.db, self.settings, self.config = database, settings, config
        self.worker, self.agents = worker, agents
        self.documents, self.artifacts = (
            DocumentStore(settings.storage_dir),
            DocumentStore(settings.artifact_dir),
        )
        self.reports = DocumentationService(database, settings.artifact_dir, config.documentation)
        self.clocks: dict[uuid.UUID, ActiveRunClock] = {}
        from research_engine.services.search import TavilySearchClient

        self.search_client = TavilySearchClient(config.search.api_key_env)
        self.acquisition_retriever: Any = None
        self.evidence_writer: Any = None
        self.retriever = SafeRetriever(
            config.research.max_download_bytes,
            config.search.retries,
            config.research.allowed_domains,
        )

    async def create_run(self, project_id: uuid.UUID, *, mode: str = "live") -> ResearchRun:
        await self.reports.assert_ready()
        await assert_runtime_ready(self.db)
        if self.config.acquisition.enabled:
            async with self.db.transaction() as session:
                if not await session.scalar(
                    text(
                        "SELECT to_regclass('research.acquisition_documents') IS NOT NULL AND to_regclass('research.source_passages') IS NOT NULL"
                    )
                ):
                    raise ValueError(
                        "Evidence acquisition schema is missing; run research-engine db migrate"
                    )
        async with self.db.transaction() as session:
            if not await session.scalar(
                text(
                    "SELECT to_regclass('research.investigation_plans') IS NOT NULL AND to_regclass('research.research_assessments') IS NOT NULL AND to_regclass('research.task_revisions') IS NOT NULL"
                )
            ):
                raise ValueError("Planning schema is missing; run research-engine db migrate")
        async with self.db.transaction() as session:
            await TaskRepository(session, project_id).project_lock()
            active = await session.scalar(
                select(ResearchRun.id).where(
                    ResearchRun.project_id == project_id,
                    ResearchRun.status.in_(["created", "running", "paused", "review"]),
                )
            )
            if active:
                raise ValueError(f"Project already has an active run: {active}")
            project = await session.get(ResearchProject, project_id)
            assert project
            project_config = ProjectResearchConfig.model_validate(
                project.settings.get("research_config", {})
            )
            prompts = {
                role: prompt_for(role, self.settings.prompt_dir)
                + "\nTRUSTED PROJECT POLICY:\n"
                + json.dumps(
                    {
                        "methodology": project_config.methodology.model_dump(),
                        "evidence_policy": project_config.evidence_policy.model_dump(),
                        "human_review_gates": project_config.human_review_gates.model_dump(),
                    },
                    ensure_ascii=False,
                )
                + (
                    "\nTRUSTED PROJECT INSTRUCTION EXTENSION:\n"
                    + project_config.agent_instructions[role]
                    if role in project_config.agent_instructions
                    else ""
                )
                for role in (
                    (set(self.config.agents) - {"embeddings"})
                    | {
                        "director",
                        "researcher",
                        "extractor",
                        "verifier",
                        "critic",
                        "analyst",
                        "synthesis",
                    }
                )
            }
            run = ResearchRun(
                provenance={
                    "project_config": project_config.model_dump(mode="json"),
                    "prompts": prompts,
                    "prompt_hashes": {
                        r: hashlib.sha256(v.encode()).hexdigest() for r, v in prompts.items()
                    },
                },
                project_id=project_id,
                mode=mode,
                config_hash=self.config.fingerprint(),
                settings=config_snapshot(self.config),
                status="created",
                active_seconds=0.0,
                wave=0,
            )
            session.add(run)
            await session.flush()
            await session.execute(
                insert(ResearchBudget)
                .values(
                    project_id=project_id,
                    scope="project",
                    scope_id=project_id,
                    limit=Decimal(str(self.config.limits.max_cost)),
                )
                .on_conflict_do_nothing(index_elements=["project_id", "scope", "scope_id"])
            )
            session.add(
                ResearchBudget(
                    project_id=project_id,
                    scope="run",
                    scope_id=run.id,
                    limit=Decimal(str(self.config.limits.max_cost)),
                )
            )
            return run

    async def operation(
        self,
        project_id: uuid.UUID,
        run_id: uuid.UUID,
        task_id: uuid.UUID | None,
        key: str,
        role: str,
        schema: type[T],
        call: Callable[[], Awaitable[tuple[T, dict[str, Any]]]],
        *,
        request: dict[str, Any] | None = None,
        validate: Callable[[T], None] | None = None,
    ) -> T:
        operation_started = time.monotonic()
        dispatch_attempt = str(uuid.uuid4())
        dispatch_tracked = role == "acquisition_search" or (
            isinstance(self.agents, StructuredProvider)
            and role in self.config.agents
            and role != "researcher"
            and (role != "acquisition_writer" or bool(request and "response_schema" in request))
        )
        if task_id:
            async with self.db.transaction() as session:
                task = await TaskRepository(session, project_id).get(task_id)
                if task.provenance.get("investigation_epoch"):
                    key = f"epoch:{task.provenance['investigation_epoch']}:{key}"
        async with self.db.transaction() as session:
            existing = await session.scalar(
                select(AgentExecution).where(
                    AgentExecution.run_id == run_id, AgentExecution.operation_key == key
                )
            )
            if (
                role == "acquisition_search"
                and self.config.acquisition.question_driven
                and self.config.acquisition.question_driven.enabled
            ):
                guard_key, recovery = key, 0
                while (
                    existing
                    and existing.status == "failed"
                    and existing.error in {"BudgetExhausted", "StageBudgetExhausted"}
                    and existing.provenance.get("failure", {}).get("dispatched") is False
                ):
                    started = await session.scalar(
                        select(AuditEvent.id)
                        .where(
                            AuditEvent.run_id == run_id,
                            AuditEvent.event == "provider_dispatch_started",
                            AuditEvent.details["execution_id"].astext == str(existing.id),
                        )
                        .limit(1)
                    )
                    if started:
                        break
                    recovery += 1
                    key = f"{guard_key}:guard-recovery:{recovery}"
                    existing = await session.scalar(
                        select(AgentExecution).where(
                            AgentExecution.run_id == run_id,
                            AgentExecution.operation_key == key,
                        )
                    )
            if existing:
                if existing.status == "completed":
                    if (
                        schema is WorkerResult
                        and existing.output
                        and "artifact_location" in existing.output
                    ):
                        payload = self.artifacts.read(
                            project_id,
                            existing.output["artifact_location"],
                            existing.output["content_hash"],
                        )
                        return schema.model_validate_json(payload)
                    return schema.model_validate(existing.output)
                if existing.status == "started":
                    raise UncertainOperation(f"Operation outcome uncertain: {key}")
                existing.status = "started"
                existing.retry_count += 1
                execution_id = existing.id
            else:
                new_execution = AgentExecution(
                    project_id=project_id,
                    run_id=run_id,
                    task_id=task_id,
                    operation_key=key,
                    agent=role,
                    status="started",
                )
                session.add(new_execution)
                await session.flush()
                execution_id = new_execution.id
            if request is not None:
                request_hash, request_location = self.artifacts.put(
                    project_id, json.dumps(request, ensure_ascii=False, default=str).encode()
                )
                await session.execute(
                    insert(Artifact)
                    .values(
                        project_id=project_id,
                        run_id=run_id,
                        task_id=task_id,
                        kind="agent_request",
                        content_hash=request_hash,
                        location=request_location,
                    )
                    .on_conflict_do_nothing(index_elements=["project_id", "kind", "content_hash"])
                )
                execution = await session.get(AgentExecution, execution_id)
                assert execution
                execution.provider = request.get("provider")
                execution.model = request.get("model")
                execution.prompt_hash = request.get("prompt_hash")
                execution.provenance = {
                    **execution.provenance,
                    "request_artifact": {
                        "location": request_location,
                        "content_hash": request_hash,
                    },
                    "input_metrics": request.get("input_metrics", {}),
                }
            if dispatch_tracked:
                execution = await session.get(AgentExecution, execution_id)
                assert execution
                execution.provenance = {
                    **execution.provenance,
                    "dispatch_attempt": dispatch_attempt,
                }

        async def persist_dispatch(event: str, details: dict[str, Any]) -> None:
            details = dict(details)
            if event == "provider_dispatch_started" and details.get("kind") == "model" and request:
                # Bind a missing-receipt safeguard to this exact dispatch before
                # contacting the provider. Unsupported profiles stay unbounded.
                assignment = self.config.models.get(self.config.agents.get(role, ""))
                candidates = [assignment] if assignment else []
                if assignment:
                    candidates.extend(self.config.models[name] for name in assignment.fallbacks)
                profile = next(
                    (
                        p
                        for p in candidates
                        if p
                        and p.provider == details.get("provider")
                        and p.model == details.get("model")
                    ),
                    None,
                )
                if profile:
                    bound = bound_model_request(
                        {**request, "provider": profile.provider, "model": profile.model},
                        profile,
                        contingency_fraction=self.config.accounting.interrupted_contingency_fraction,
                        request_artifact_content_hash=request_hash,
                    )
                    if bound:
                        details["exposure_bound"] = bound
            if "response_text" in details:
                response_hash, response_location = self.artifacts.put(
                    project_id, details.pop("response_text").encode()
                )
                details["response_artifact"] = {
                    "content_hash": response_hash,
                    "location": response_location,
                }
            async with self.db.transaction() as session:
                policy = self.config.acquisition.question_driven
                if event == "provider_dispatch_started" and policy and policy.enabled:
                    resources = ResearchStageBudget(policy)
                    stage = resources.stage_for(role, key, (request or {}).get("context"))
                    stage = stage or {
                        "acquisition_search": "acquisition",
                        "acquisition_extractor": "extraction",
                        "verifier": "verification",
                        "acquisition_coverage": "coverage",
                        "acquisition_writer": "report",
                        "critic": "criticism",
                    }.get(role)
                    if stage:
                        # Serialize resource measurement and the durable dispatch
                        # record; provider transport begins only after commit.
                        await TaskRepository(session, project_id).project_lock()
                        task = await session.get(ResearchTask, task_id) if task_id else None
                        pending = (
                            await unsettled_executions(session, run_id, task_id) if task_id else []
                        )
                        measured = [await execution_components(session, row) for row in pending]
                        if any(unbounded for _, unbounded in measured):
                            raise BudgetExhausted(
                                "Unbounded provider exposure blocks research-stage dispatch"
                            )
                        available = (
                            (
                                Decimal(
                                    str(task.provenance.get("reservation", task.estimated_cost))
                                )
                                - combine([part for part, _ in measured]).exposure
                            )
                            if task
                            else None
                        )
                        if details.get("kind") == "model" and request:
                            # Select the assigned effective profile, including its
                            # output cap, rather than another same-model profile.
                            assigned = self.config.models.get(self.config.agents.get(role, ""))
                            names = (
                                [self.config.agents[role], *assigned.fallbacks] if assigned else []
                            )
                            selected = next(
                                (
                                    self.config.models[name]
                                    for name in names
                                    if self.config.models[name].provider == details.get("provider")
                                    and self.config.models[name].model == details.get("model")
                                ),
                                None,
                            )
                            if selected is None:
                                raise BudgetExhausted(
                                    "Cannot establish effective research-stage model profile"
                                )
                            details["research_resources"] = await resources.before_model(
                                session,
                                project_id=project_id,
                                run_id=run_id,
                                task_id=task_id,
                                stage=stage,
                                role=role,
                                key=key,
                                request=request,
                                profile=selected,
                                available_usd=available,
                            )
                        elif details.get("kind") == "search":
                            details["research_resources"] = await resources.before_search(
                                session,
                                project_id=project_id,
                                run_id=run_id,
                                task_id=task_id,
                                stage=stage,
                                key=key,
                                parameters=(request or {}).get("parameters", {}),
                                usd_per_credit=self.config.accounting.search_usd_per_credit,
                                available_usd=available,
                            )
                session.add(
                    AuditEvent(
                        project_id=project_id,
                        run_id=run_id,
                        task_id=task_id,
                        actor=role,
                        event=event,
                        details={
                            **details,
                            "execution_id": str(execution_id),
                            "dispatch_attempt": dispatch_attempt,
                        },
                    )
                )

        observer_token = observer.set(persist_dispatch)
        call_dispatched = False
        try:
            await self._operation_preflight(
                project_id, run_id, task_id, role, schema, request=request
            )
            if self.config.acquisition.enabled and (
                role.startswith("acquisition_")
                or role.startswith("verifier")
                or (role == "critic" and self.config.workflow.research_only)
            ):
                async with self.db.transaction() as session:
                    current = await session.get(ResearchRun, run_id)
                    assert current
                    remaining = self.config.limits.max_seconds - await self._active_elapsed(current)
                    if task_id is not None:
                        # Preserve the investigation timeout across stage recovery.
                        # Completed durations and immutable failure audit durations
                        # include prior retries; receipt replay consumes no new call.
                        completed = await session.scalar(
                            select(
                                func.coalesce(func.sum(AgentExecution.duration_seconds), 0)
                            ).where(
                                AgentExecution.run_id == run_id,
                                AgentExecution.task_id == task_id,
                                AgentExecution.status == "completed",
                                AgentExecution.agent.like("acquisition_%")
                                | AgentExecution.agent.like("verifier%")
                                | (
                                    AgentExecution.agent == "critic"
                                    if self.config.workflow.research_only
                                    else False
                                ),
                            )
                        )
                        failed = list(
                            await session.scalars(
                                select(AuditEvent).where(
                                    AuditEvent.run_id == run_id,
                                    AuditEvent.task_id == task_id,
                                    AuditEvent.event == "agent_operation_failed",
                                )
                            )
                        )
                        used = float(completed or 0) + sum(
                            float(a.details.get("duration_seconds") or 0)
                            for a in failed
                            if a.actor.startswith(("acquisition_", "verifier"))
                            or (a.actor == "critic" and self.config.workflow.research_only)
                        )
                        remaining = min(remaining, self.config.research.timeout - used)
                profile = self.config.models.get(self.config.agents.get(role, ""))
                if remaining <= 0 or (profile and remaining < profile.timeout):
                    raise ExecutionDeadlineError(
                        "Investigation or workflow active execution allowance exhausted"
                    )
                try:
                    call_dispatched = True
                    async with asyncio.timeout(remaining):
                        result, metadata = await call()
                except TimeoutError as exc:
                    raise ExecutionDeadlineError(
                        "Investigation or workflow active execution allowance exhausted; partial stages retained"
                    ) from exc
            else:
                call_dispatched = True
                result, metadata = await call()
            result = schema.model_validate(result.model_dump())
            try:
                reject_nul(result.model_dump(mode="json"))
            except ValueError as error:
                hash_, location = self.artifacts.put(project_id, result.model_dump_json().encode())
                raise OperationValidationError(
                    str(error), metadata, {"content_hash": hash_, "location": location}, stage=role
                ) from error
            if validate:
                try:
                    validate(result)
                except ValueError as error:
                    hash_, location = self.artifacts.put(
                        project_id, result.model_dump_json().encode()
                    )
                    raise OperationValidationError(
                        str(error),
                        metadata,
                        {"content_hash": hash_, "location": location},
                        stage=key.split(f"{task_id}:", 1)[-1] if task_id else role,
                        validation=getattr(error, "validation_details", None),
                    ) from error
        except Exception as exc:
            async with self.db.transaction() as session:
                execution = await session.get(AgentExecution, execution_id)
                assert execution
                execution.status, execution.error = "failed", type(exc).__name__
                diagnostics = getattr(exc, "failure_diagnostics", None) or failure_details(exc)
                diagnostics.setdefault(
                    "stage", key.split(f"{task_id}:", 1)[-1] if task_id else role
                )
                if role == "acquisition_fetch":
                    diagnostics["category"] = "document_processing_failure"
                    diagnostics["provider_dispatched"] = False
                if not getattr(exc, "failure_diagnostics", None):
                    exc.failure_diagnostics = diagnostics  # type: ignore[attr-defined]
                execution.duration_seconds = time.monotonic() - operation_started
                attempts = diagnostics.get("attempts", [])
                execution.retry_count += max(
                    0, sum(bool(a.get("dispatched")) for a in attempts) - 1
                )
                if dispatch_tracked:
                    call_dispatched = bool(
                        await session.scalar(
                            select(AuditEvent.id)
                            .where(
                                AuditEvent.run_id == run_id,
                                AuditEvent.event == "provider_dispatch_started",
                                AuditEvent.details["execution_id"].astext == str(execution_id),
                                AuditEvent.details["dispatch_attempt"].astext == dispatch_attempt,
                            )
                            .limit(1)
                        )
                    )
                diagnostics = {**diagnostics, "dispatched": call_dispatched}
                execution.provenance = {**execution.provenance, "failure": diagnostics}
                rejected_output = getattr(exc, "output_artifact", None)
                if rejected_output:
                    execution.output = {**rejected_output, "rejected": True}
                    await session.execute(
                        insert(Artifact)
                        .values(
                            project_id=project_id,
                            run_id=run_id,
                            task_id=task_id,
                            kind="acquisition_rejected_output",
                            content_hash=rejected_output["content_hash"],
                            location=rejected_output["location"],
                            provenance={"authoritative_evidence": False},
                        )
                        .on_conflict_do_nothing(
                            index_elements=["project_id", "kind", "content_hash"]
                        )
                    )
                partial = getattr(exc, "partial_result", None)
                if partial is not None:
                    execution.provider, execution.model = partial.provider, partial.model
                    digest, location = self.artifacts.put(
                        project_id, partial.model_dump_json().encode()
                    )
                    execution.output = {
                        "artifact_location": location,
                        "content_hash": digest,
                        "unverified": True,
                        "partial": True,
                    }
                    await session.execute(
                        insert(Artifact)
                        .values(
                            project_id=project_id,
                            run_id=run_id,
                            task_id=task_id,
                            kind="partial_worker_result",
                            provenance={
                                "classification": "unverified",
                                "authoritative_evidence": False,
                            },
                            content_hash=digest,
                            location=location,
                        )
                        .on_conflict_do_nothing(
                            index_elements=["project_id", "kind", "content_hash"]
                        )
                    )
                if diagnostics.get("request"):
                    execution.provider = diagnostics["request"].get("provider")
                    execution.model = diagnostics["request"].get("model")
                    execution.prompt_hash = diagnostics["request"].get("prompt_hash")
                session.add(
                    AuditEvent(
                        project_id=project_id,
                        run_id=run_id,
                        task_id=task_id,
                        actor=role,
                        event="agent_operation_failed",
                        details={
                            "operation_key": key,
                            "execution_id": str(execution_id),
                            "failure": diagnostics,
                            "duration_seconds": execution.duration_seconds,
                            "request_artifact": execution.provenance.get("request_artifact"),
                        },
                    )
                )
                failure_usage = getattr(exc, "usage_metadata", None)
                if self.config.acquisition.enabled and not call_dispatched:
                    failure_usage = {
                        "usage_complete": True,
                        "actual_cost": 0,
                        "accounting_components": {},
                    }
                if failure_usage:
                    execution.provenance = {**execution.provenance, **failure_usage}
                    session.add(
                        AuditEvent(
                            project_id=project_id,
                            run_id=run_id,
                            task_id=task_id,
                            actor=role,
                            event="agent_failed_usage",
                            details={
                                "operation_key": key,
                                "execution_id": str(execution_id),
                                "usage": failure_usage,
                            },
                        )
                    )
                for fallback_event in getattr(exc, "fallback_events", []):
                    session.add(
                        AuditEvent(
                            project_id=project_id,
                            run_id=run_id,
                            task_id=task_id,
                            actor=role,
                            event="model_fallback",
                            details=fallback_event,
                        )
                    )
            raise
        finally:
            observer.reset(observer_token)
        async with self.db.transaction() as session:
            execution = await session.get(AgentExecution, execution_id)
            assert execution
            execution.status = "completed"
            execution.duration_seconds = time.monotonic() - operation_started
            if schema is WorkerResult:
                digest, location = self.artifacts.put(project_id, result.model_dump_json().encode())
                execution.output = {"artifact_location": location, "content_hash": digest}
            else:
                execution.output = result.model_dump(mode="json")
            for field in ("provider", "model", "prompt_hash", "duration_seconds"):
                if field in metadata:
                    setattr(execution, field, metadata[field])
            execution.retry_count += int(metadata.get("retry_count", 0))
            execution.provenance = {**execution.provenance, **metadata}
            for event in metadata.get("fallback_events", []):
                session.add(
                    AuditEvent(
                        project_id=project_id,
                        run_id=run_id,
                        task_id=task_id,
                        actor=role,
                        event="model_fallback",
                        details=event,
                    )
                )
            logger.info(
                "agent_completed",
                project_id=str(project_id),
                run_id=str(run_id),
                task_id=str(task_id) if task_id else None,
                agent=role,
                **{
                    k: v for k, v in metadata.items() if k not in {"fallback_events", "prompt_hash"}
                },
            )
        return result

    async def _active_elapsed(self, run: ResearchRun) -> float:
        clock = self.clocks.get(run.id)
        return await clock.elapsed() if clock else (active_elapsed(run) or 0.0)

    async def _pause_clock(self, run_id: uuid.UUID) -> None:
        if clock := self.clocks.get(run_id):
            await clock.pause()

    async def _start_clock(self, run_id: uuid.UUID) -> None:
        if clock := self.clocks.get(run_id):
            await clock.start()

    async def _operation_preflight(
        self,
        project_id: uuid.UUID,
        run_id: uuid.UUID,
        task_id: uuid.UUID | None,
        role: str,
        schema: type[T],
        *,
        request: dict[str, Any] | None = None,
    ) -> None:
        if self.config.workflow.research_only and role in {"analyst", "director", "synthesis"}:
            raise ValueError(
                "Research-only execution prohibits commercial and strategic model dispatch"
            )
        async with self.db.transaction() as session:
            run = await session.get(ResearchRun, run_id)
            assert run
            if run.status == "cancelled":
                raise ValueError("Run was cancelled")
            if run.mode == "synthetic":
                return
            elapsed = await self._active_elapsed(run)
            if elapsed >= self.config.limits.max_seconds:
                raise ExecutionDeadlineError("Run duration limit reached")
            if role in {"acquisition_snapshot", "acquisition_fetch"}:
                return
            if self.config.acquisition.enabled and role not in {"acquisition_search", "researcher"}:
                count = await cumulative_model_dispatches(session, run_id, task_id)
                profile = self.config.models.get(self.config.agents.get(role, ""))
                if (
                    count + 1 + (profile.retries if profile else 0)
                    > self.config.acquisition.max_model_calls
                ):
                    raise BudgetExhausted(
                        "Investigation model-call ceiling cannot cover the next bounded operation"
                    )
            task = await TaskRepository(session, project_id).get(task_id) if task_id else None
            operations = list(
                await session.scalars(
                    select(AgentExecution).where(
                        AgentExecution.run_id == run_id,
                        AgentExecution.task_id == task_id,
                        AgentExecution.status == "completed",
                    )
                )
            )
            if task and task.provenance.get("investigation_epoch"):
                operations = [
                    e
                    for e in operations
                    if e.operation_key.startswith(
                        f"epoch:{task.provenance['investigation_epoch']}:"
                    )
                ]
            if task and task.provenance.get("processing_settlement_key"):
                # This reservation covers only unfinished processing. Research and
                # saved verifier receipts were settled by the original attempt.
                unpaid_ids = {e.id for e in await unsettled_executions(session, run_id, task.id)}
                operations = [e for e in operations if e.id in unpaid_ids]
            consumed = (
                0
                if task is None
                else sum(
                    float(
                        e.provenance.get("accounted_cost")
                        or e.provenance.get("actual_cost")
                        or e.provenance.get("reported_cost")
                        or e.provenance.get("estimated_cost")
                        or 0
                    )
                    for e in operations
                )
            )
            if self.config.acquisition.processing_version == 2 and task:
                # Failed responses can still be fully billed. Charge receipts,
                # rather than filtering expenditure by downstream success.
                pending = await unsettled_executions(session, run_id, task.id)
                measured = [await execution_components(session, row) for row in pending]
                if any(unknown for _, unknown in measured):
                    raise BudgetExhausted(
                        "Unreconciled provider dispatch requires receipt recovery before further spending"
                    )
                consumed = float(combine([component for component, _ in measured]).exposure)
            if task:
                consumed += sum(
                    float(
                        search_components(
                            e.provenance.get("worker_usage", {}), self.config
                        ).exposure
                    )
                    for e in operations
                    if e.agent == "researcher"
                    and not e.provenance.get("worker_usage", {}).get("worker_total_cost_complete")
                    and e.provider != "synthetic"
                )
            if (
                self.config.acquisition.enabled
                and task
                and (
                    role == "acquisition_search"
                    or any(
                        e.agent == "acquisition_search" and e.provider != "cache"
                        for e in operations
                    )
                )
            ):
                if self.config.acquisition.processing_version == 1:
                    consumed += self.config.accounting.search_contingency_usd
            if role == "researcher":
                return  # Upstream reports cost afterwards; the entire attempt is already reserved.
            if role == "acquisition_search":
                cost = (
                    self.config.acquisition.max_search_attempts
                    * 2
                    * self.config.accounting.search_usd_per_credit
                )
                allocation = (
                    float(task.provenance.get("reservation", task.estimated_cost)) if task else 0
                )
                if consumed + cost > allocation:
                    raise BudgetExhausted(
                        "Task allocation cannot cover the next bounded search request"
                    )
                return
            assignment = self.config.agents.get(role)
            if not assignment:
                raise ValueError(f"Missing model assignment: {role}")
            profile = self.config.models[assignment]
            if self.config.limits.max_seconds - elapsed < profile.timeout:
                raise ExecutionDeadlineError(
                    "Remaining workflow duration cannot cover a full model attempt"
                )
            # UTF-8 byte count is an intentionally conservative token upper bound.
            worst_case = 0.0
            for name in [assignment, *profile.fallbacks]:
                candidate = self.config.models[name]
                if candidate.input_per_million <= 0 or candidate.output_per_million <= 0:
                    raise ValueError(
                        "Paid structured calls require explicit nonzero estimated model pricing"
                    )
                input_bound = (
                    (
                        len(json.dumps(request.get("context", {}), ensure_ascii=False).encode())
                        + len((request.get("system_prompt") or "").encode())
                        + len(json.dumps(request.get("response_schema", {})).encode())
                        + 2048
                    )
                    if request and self.config.acquisition.processing_version == 2
                    else (
                        candidate.max_context_chars * 4
                        + len(run.provenance.get("prompts", {}).get(role, "").encode())
                        + len(json.dumps(schema.model_json_schema()).encode())
                        + 8000
                    )
                )
                per_call = (
                    (input_bound) * candidate.input_per_million
                    + candidate.max_output_tokens * candidate.output_per_million
                ) / 1_000_000
                worst_case += per_call * (candidate.retries + 1)
            allocation = (
                float(task.provenance.get("reservation", task.estimated_cost))
                if task
                else min(
                    ProjectResearchConfig.model_validate(
                        run.provenance.get("project_config", {})
                    ).planning.operation_budget,
                    self.config.limits.task_cost,
                )
            )
            if consumed + worst_case > allocation:
                raise BudgetExhausted(
                    "Task allocation cannot cover the next bounded provider operation"
                )
            if self.config.acquisition.processing_version == 2 and role != "acquisition_writer":
                fraction = (
                    1.0
                    if role in {"acquisition_planner", "acquisition_extractor"}
                    else 0.5
                    if role.startswith("verifier")
                    else 0.25
                )
                reserve = min(self.config.acquisition.downstream_reserve_usd * fraction, allocation)
                if consumed + worst_case + reserve > allocation:
                    raise BudgetExhausted(
                        "Acquisition stopped to preserve downstream verification/report capacity"
                    )

    async def agent(
        self,
        project_id: uuid.UUID,
        run_id: uuid.UUID,
        task_id: uuid.UUID | None,
        suffix: str,
        role: str,
        schema: type[T],
        context: dict[str, Any],
        *,
        lossless: bool = False,
        validate: Callable[[T], None] | None = None,
    ) -> T:
        if self.config.workflow.research_only and role in {"analyst", "director", "synthesis"}:
            raise ValueError(
                "Research-only execution prohibits commercial analysis and strategic synthesis"
            )
        async with self.db.transaction() as session:
            run = await session.get(ResearchRun, run_id)
            assert run
            prompt = run.provenance.get("prompts", {}).get(role)
            remaining_seconds = (
                max(
                    0.0,
                    self.config.limits.max_seconds - await self._active_elapsed(run),
                )
                if run.mode != "synthetic"
                else None
            )
        if self.config.workflow.research_only:
            from research_engine.providers.openai import prompt_for as scope_prompt

            if role == "critic":
                prompt = scope_prompt("critic_research_only")
            prompt = (
                (prompt or scope_prompt(role, self.settings.prompt_dir))
                + "\nCURRENT AUTHORIZED SCOPE: Factual research only. Challenge factual support, source authority, contrary original evidence, missing coverage, dates, scope and independence. Do not evaluate commercial attractiveness, recommend a business route or propose strategic/business decisions. Minimise personal information; no personal contact/identity datasets. Respect source quotation, retention and redistribution flags. Project commercial planning instructions are outside this execution's scope."
            )
        if self.config.acquisition.processing_version == 2:
            prompt = (prompt or prompt_for(role, self.settings.prompt_dir)) + (
                "\nPROCESSING PROTOCOL V2: The requested schema is authoritative. Select only supplied persistent passage/evidence/claim IDs; the application binds original text. Never reproduce source quotations in reference fields. Return every required item independently; report incomplete/overflow honestly rather than omit material information. Use exact operational jurisdiction IDs separately from legal origin. Follow explicit correction feedback without relaxing evidence or source permissions. Reporting statements must identify their exact supporting IDs and verified/provisional status."
            )
        if role in {"director", "critic"}:
            context["technical_evidence_policy"] = (
                "Contradictory evidence requires verified supporting and opposing original passages for the same claim. Distinguish unsupported_claim, missing_evidence, retrieval_failure and incomplete_coverage using gaps. Retry original coverage before redundant followups. All information_value scores use 0–1. Use only task_action_registry valid_actions. Technical execution failure is not evidence against a business opportunity; preserve the original research questions and requirements."
            )
        assignment = self.config.agents.get(role)
        profiles = [
            self.config.models[n]
            for n in ([assignment, *self.config.models[assignment].fallbacks] if assignment else [])
        ]
        cap = min([p.max_context_chars for p in profiles] or [30000])
        if lossless or role.startswith("acquisition_"):
            if len(json.dumps(context, ensure_ascii=False)) > cap - 500:
                raise ValueError(
                    "Complete evidence context exceeds model profile; use smaller whole-passage batches"
                )
        else:
            context = bounded_context(context, cap - 500)
        payload = json.dumps(context, ensure_ascii=False)
        request = {
            "role": role,
            "profile": assignment,
            "provider": profiles[0].provider if profiles else None,
            "model": profiles[0].model if profiles else None,
            "context": context,
            "system_prompt": prompt,
            "response_schema": strict_schema(schema),
            "prompt_hash": hashlib.sha256((prompt or "").encode()).hexdigest(),
            "input_metrics": {
                "body_chars": len(payload),
                "body_utf8_bytes": len(payload.encode()),
                "system_prompt_chars": len(prompt or ""),
                "schema_chars": len(json.dumps(strict_schema(schema))),
                "schema_name": schema.__name__,
            },
        }
        if prompt:
            context["_system_prompt"] = prompt
        if remaining_seconds is not None:
            context["_remaining_seconds"] = remaining_seconds
        if self.config.acquisition.processing_version == 2:
            context["_semantic_repair_managed"] = True
        # Copy before adding private runtime fields to the provider context.
        request["context"] = {
            k: v for k, v in context.items() if k not in {"_system_prompt", "_remaining_seconds"}
        }
        return await self.operation(
            project_id,
            run_id,
            task_id,
            f"{task_id}:{suffix}",
            role,
            schema,
            lambda: self.agents.generate(role, context, schema),
            request=request,
            validate=validate,
        )

    async def _strategic_stage(self, project_id: uuid.UUID, run_id: uuid.UUID, stage: str) -> None:
        if self.config.workflow.research_only:
            return  # Research-only scope has no business strategy or Director dispatch.
        event_key = f"{run_id}:{stage}"
        async with self.db.transaction() as session:
            run = await session.get(ResearchRun, run_id)
            assert run
            pc = ProjectResearchConfig.model_validate(run.provenance.get("project_config", {}))
            if not pc.planning.enabled or (stage != "initial" and not pc.planning.wave_planning):
                return
            if await session.scalar(
                select(InvestigationPlan.id).where(
                    InvestigationPlan.project_id == project_id,
                    InvestigationPlan.event_key == event_key,
                )
            ):
                return
        data = await project_snapshot(self.db, project_id, include_documentation=False)
        data["project"]["settings"]["research_config"] = pc.model_dump(mode="json")
        context = knowledge_context(
            data,
            " ".join(
                [
                    data["project"]["description"],
                    *[o["text"] for o in data["objectives"]],
                    *[t["text"] for t in data["tasks"] if t["status"] == "pending"],
                ]
            ),
        )
        context["stage"] = stage
        context["execution_limits"] = self.config.limits.model_dump(mode="json")
        context["budgets"] = data["budgets"]
        backgrounds = []
        for artifact in data["artifacts"]:
            if artifact["kind"] != "imported_unverified_document":
                continue
            content = self.documents.read(
                project_id, artifact["location"], artifact["content_hash"]
            )
            normalized_background, background_transform = normalize_text(
                extract_text(content, normalize=False)
            )
            backgrounds.append(
                {
                    "id": artifact["id"],
                    "content_hash": artifact["content_hash"],
                    "provenance": artifact["provenance"],
                    "untrusted_content": normalized_background,
                    "text_normalization": background_transform,
                }
            )
        context["background_documents"] = backgrounds
        digest, location = self.artifacts.put(project_id, json.dumps(context, default=str).encode())
        context["full_context_artifact"] = {"location": location, "content_hash": digest}
        full_context = context
        context_limit = self.config.workflow.strategic_context_chars or pc.planning.context_chars
        context = bounded_context(context, context_limit)
        # Protect the compact full ID/action registry from generic relevance packing.
        context["task_action_registry"] = [
            {"id": t["id"], "status": t["status"], "valid_actions": valid_actions(t["status"])}
            for t in data["tasks"]
        ]
        context["decision_registry"] = [
            {"id": d["id"], "key": d["logical_key"], "status": d["status"]}
            for d in data["decisions"]
        ]
        context["repair_policy"] = (
            "Do not propose invalid transitions. Use retry for a new execution preserving history, or new questions for replacement/decomposition; failed questions may be deferred."
        )
        allocation = Decimal(str(min(pc.planning.operation_budget, self.config.limits.task_cost)))
        async with self.db.transaction() as session:
            await TaskRepository(session, project_id).project_lock()
            run = await session.get(ResearchRun, run_id)
            assert run
            reservations = run.provenance.get("planning_reservations", {})
            if event_key not in reservations:
                try:
                    await BudgetManager(session, project_id).reserve(run_id, None, allocation)
                except BudgetExhausted:
                    run.status, run.stop_reason = "completed", "budget_exhausted"
                    return
                run.provenance = {
                    **run.provenance,
                    "planning_reservations": {**reservations, event_key: str(allocation)},
                }
        try:
            plan = await self.agent(
                project_id, run_id, None, stage, "director", StrategicPlan, context
            )
        except UncertainOperation:
            async with self.db.transaction() as session:
                await self._request_review(
                    session,
                    project_id,
                    run_id,
                    f"uncertain-planning:{stage}",
                    "Planning dispatch has no receipt; resolve conservatively before further calls",
                    {"uncertain_planning": event_key, "allocation": str(allocation)},
                )
            return
        except Exception as exc:
            async with self.db.transaction() as session:
                execution = await session.scalar(
                    select(AgentExecution).where(
                        AgentExecution.run_id == run_id,
                        AgentExecution.operation_key == f"None:{stage}",
                    )
                )
                diagnostics = getattr(exc, "failure_diagnostics", None) or failure_details(exc)
                attempts = diagnostics.get("attempts", [])
                undispatched = isinstance(exc, (BudgetExhausted, ExecutionDeadlineError)) or bool(
                    attempts and not any(a.get("dispatched") for a in attempts)
                )
                await BudgetManager(session, project_id).settle(
                    run_id,
                    None,
                    allocation,
                    Decimal(0) if undispatched else allocation,
                    operation_key=event_key,
                    provider=execution.provider if execution and execution.provider else "unknown",
                    model=execution.model if execution else None,
                    details={
                        "error_type": type(exc).__name__,
                        "failure": diagnostics,
                        "billing_unknown": not undispatched
                        and not bool(getattr(exc, "usage_metadata", {}).get("usage_complete")),
                        "conservative_allocation_charge": False,
                        "accounting": (
                            components_from_usage({})
                            if undispatched
                            else interrupted_components(
                                components_from_usage(
                                    getattr(exc, "usage_metadata", {}),
                                    provider=(execution.provider or "unknown")
                                    if execution
                                    else "unknown",
                                    agent="director",
                                ),
                                allocation,
                                self.config.accounting,
                            )
                        ).model_dump(mode="json"),
                    },
                )
                run = await session.get(ResearchRun, run_id)
                assert run
                run.status, run.stop_reason = (
                    ("completed", "execution_limits")
                    if isinstance(exc, ExecutionDeadlineError)
                    or (attempts and attempts[-1].get("category") == "execution_limit")
                    else ("completed", "budget_exhausted")
                    if isinstance(exc, BudgetExhausted)
                    else ("failed", "planning_failed")
                )
                run.provenance = {
                    **run.provenance,
                    "failure": {
                        **diagnostics,
                        "stage": stage,
                        "execution_id": str(execution.id) if execution else None,
                        "operation_key": f"None:{stage}",
                        "restart_required": True,
                        "message": diagnostics.get("message")
                        or (
                            str(exc)
                            if isinstance(exc, (BudgetExhausted, ExecutionDeadlineError))
                            else "Planning failed: " + type(exc).__name__
                        ),
                    },
                }
                logger.error(
                    "planning_failed",
                    project_id=str(project_id),
                    run_id=str(run_id),
                    agent="director",
                    error_type=(attempts[-1].get("error_type") if attempts else type(exc).__name__),
                    error_category=(
                        attempts[-1].get("category") if attempts else diagnostics.get("category")
                    ),
                    duration_seconds=execution.duration_seconds if execution else None,
                )
            return
        async with self.db.transaction() as session:
            await TaskRepository(session, project_id).project_lock()
            run = await session.get(ResearchRun, run_id)
            assert run
            execution = await session.scalar(
                select(AgentExecution).where(
                    AgentExecution.run_id == run_id, AgentExecution.operation_key == f"None:{stage}"
                )
            )
            assert execution
            receipt = execution.provenance
            known = execution.provider == "synthetic" or receipt.get("usage_complete", False)
            measured = Decimal(
                str(receipt.get("accounted_cost") or receipt.get("estimated_cost") or 0)
            )
            await BudgetManager(session, project_id).settle(
                run_id,
                None,
                allocation,
                measured,
                operation_key=event_key,
                provider=execution.provider or "unknown",
                model=execution.model,
                cost_kind="reported" if receipt.get("actual_cost") is not None else "estimated",
                details={
                    **receipt,
                    "accounting": (
                        components_from_usage(
                            receipt, provider=execution.provider or "unknown", agent="director"
                        )
                        if known
                        else interrupted_components(
                            components_from_usage(
                                receipt, provider=execution.provider or "unknown", agent="director"
                            ),
                            allocation,
                            self.config.accounting,
                        )
                    ).model_dump(mode="json"),
                },
                input_tokens=receipt.get("input_tokens"),
                output_tokens=receipt.get("output_tokens"),
            )
            count = await session.scalar(
                select(func.count())
                .select_from(InvestigationPlan)
                .where(InvestigationPlan.project_id == project_id)
            )
            record = InvestigationPlan(
                project_id=project_id,
                run_id=run_id,
                event_key=event_key,
                stage=stage,
                version=int(count or 0) + 1,
                payload=plan.model_dump(mode="json"),
                context={
                    "projection": context,
                    "full_context_artifact": full_context["full_context_artifact"],
                    "prompt_hash": run.provenance.get("prompt_hashes", {}).get("director"),
                },
                status="proposed",
            )
            session.add(record)
            await session.flush()
            gate = (stage == "initial" and pc.planning.approve_initial_plan) or bool(
                plan.new_objectives or plan.decision_changes
            )
            if gate:
                await self._request_review(
                    session,
                    project_id,
                    run_id,
                    f"plan:{record.id}",
                    plan.rationale,
                    {
                        "plan_id": str(record.id),
                        "material_changes": bool(plan.new_objectives or plan.decision_changes),
                    },
                )
            else:
                record_id = record.id
                try:
                    async with session.begin_nested():
                        await apply_plan(session, record, pc, self.config)
                except ValueError as exc:
                    restored = await session.get(InvestigationPlan, record_id)
                    assert restored
                    record = restored
                    record.status = "rejected"
                    record.applied_changes = {"validation_error": str(exc)}
                    await self._request_review(
                        session,
                        project_id,
                        run_id,
                        f"invalid-plan:{record.id}",
                        "Director plan rejected by deterministic validation: " + str(exc),
                        {"rejected_plan_id": str(record.id)},
                    )
            if record.status == "applied":
                from research_engine.db.models import DecisionEvidence

                decisions = list(
                    await session.scalars(
                        select(Decision)
                        .where(Decision.project_id == project_id)
                        .order_by(Decision.version)
                    )
                )
                for decision in {d.logical_key: d for d in decisions}.values():
                    if (
                        decision.status == "proposed"
                        and decision.details.get("readiness") == "addressed"
                        and decision.details.get("requires_human_approval", True)
                    ):
                        references = list(
                            await session.scalars(
                                select(DecisionEvidence).where(
                                    DecisionEvidence.project_id == project_id,
                                    DecisionEvidence.decision_id == decision.id,
                                )
                            )
                        )
                        await self._request_review(
                            session,
                            project_id,
                            run_id,
                            f"decision-ready:{decision.id}",
                            "Strategic decision evidence requirements assessed; human approval remains required",
                            {
                                "proposed_actions": [{"decision_id": str(decision.id)}],
                                "supporting_evidence": [
                                    str(e.evidence_id)
                                    for e in references
                                    if e.stance == "supporting"
                                ],
                                "opposing_evidence": [
                                    str(e.evidence_id) for e in references if e.stance == "opposing"
                                ],
                                "plan_id_for_context": str(record.id),
                            },
                        )
                    elif decision.status == "approved" and decision.details.get(
                        "requires_reconsideration"
                    ):
                        await self._request_review(
                            session,
                            project_id,
                            run_id,
                            f"decision-challenged:{decision.id}",
                            "New evidence challenges an approved decision; preserve the approval and investigate or propose a reviewed replacement",
                            {
                                "reconsideration_decision_id": str(decision.id),
                                "challenged_claim_id": decision.details.get("challenged_claim_id"),
                            },
                        )
            await enqueue_documentation(
                session,
                project_id,
                f"strategy:{record.id}",
                "research_milestone",
                run_id=run_id,
                payload={"milestone": "strategy_revised", "plan_id": str(record.id)},
            )
        if (
            record.status == "applied"
            and stage == "initial"
            and "initial" in pc.planning.strategic_synthesis_milestones
        ):
            await self._strategic_synthesis(project_id, run_id, stage, context)

    async def _strategic_synthesis(
        self, project_id: uuid.UUID, run_id: uuid.UUID, stage: str, context: dict[str, Any]
    ) -> None:
        if self.config.workflow.research_only:
            return
        # Optional, explicitly configured model narrative. Never replaces deterministic exports.
        async with self.db.transaction() as session:
            run = await session.get(ResearchRun, run_id)
            assert run
            pc = ProjectResearchConfig.model_validate(run.provenance.get("project_config", {}))
            allocation = Decimal(
                str(min(pc.planning.operation_budget, self.config.limits.task_cost))
            )
            key = f"synthesis:{run_id}:{stage}"
            if await session.scalar(
                select(Artifact.id).where(Artifact.project_id == project_id, Artifact.kind == key)
            ):
                return
            from research_engine.db.models import UsageRecord

            if await session.scalar(
                select(UsageRecord.id).where(
                    UsageRecord.run_id == run_id, UsageRecord.operation_key == key
                )
            ):
                return
            if key not in run.provenance.get("planning_reservations", {}):
                try:
                    await BudgetManager(session, project_id).reserve(run_id, None, allocation)
                except BudgetExhausted:
                    return
                run.provenance = {
                    **run.provenance,
                    "planning_reservations": {
                        **run.provenance.get("planning_reservations", {}),
                        key: str(allocation),
                    },
                }
        try:
            output = await self.agent(
                project_id, run_id, None, key, "synthesis", Synthesis, context
            )
        except UncertainOperation:
            async with self.db.transaction() as session:
                await self._request_review(
                    session,
                    project_id,
                    run_id,
                    f"uncertain:{key}",
                    "Strategic synthesis dispatch has no receipt",
                    {"uncertain_planning": key, "allocation": str(allocation)},
                )
            return
        except Exception as exc:
            async with self.db.transaction() as session:
                await BudgetManager(session, project_id).settle(
                    run_id,
                    None,
                    allocation,
                    Decimal(0) if isinstance(exc, BudgetExhausted) else allocation,
                    operation_key=key,
                    provider="unknown",
                    details={"error_type": type(exc).__name__},
                )
            return
        async with self.db.transaction() as session:
            receipt = await session.scalar(
                select(AgentExecution).where(
                    AgentExecution.run_id == run_id, AgentExecution.operation_key == f"None:{key}"
                )
            )
            assert receipt
            measured = Decimal(
                str(
                    receipt.provenance.get("accounted_cost")
                    or receipt.provenance.get("estimated_cost")
                    or 0
                )
            )
            await BudgetManager(session, project_id).settle(
                run_id,
                None,
                allocation,
                measured,
                operation_key=key,
                provider=receipt.provider or "unknown",
                model=receipt.model,
                cost_kind="reported"
                if receipt.provenance.get("actual_cost") is not None
                else "estimated",
                details={
                    **receipt.provenance,
                    "accounting": (
                        components_from_usage(
                            receipt.provenance,
                            provider=receipt.provider or "unknown",
                            agent="synthesis",
                        )
                        if receipt.provider == "synthetic"
                        or receipt.provenance.get("usage_complete")
                        else interrupted_components(
                            components_from_usage(
                                receipt.provenance,
                                provider=receipt.provider or "unknown",
                                agent="synthesis",
                            ),
                            allocation,
                            self.config.accounting,
                        )
                    ).model_dump(mode="json"),
                },
                input_tokens=receipt.provenance.get("input_tokens"),
                output_tokens=receipt.provenance.get("output_tokens"),
            )
            allowed = {
                str(e.id)
                for e in await session.scalars(
                    select(Evidence).where(Evidence.project_id == project_id)
                )
            }
            if set(output.evidence_ids) - allowed:
                session.add(
                    AuditEvent(
                        project_id=project_id,
                        run_id=run_id,
                        actor="synthesis",
                        event="synthesis_rejected",
                        details={"reason": "Unknown or cross-project evidence"},
                    )
                )
                return
            digest, location = self.artifacts.put(project_id, output.model_dump_json().encode())
            session.add(
                Artifact(
                    project_id=project_id,
                    run_id=run_id,
                    kind=key,
                    location=location,
                    content_hash=digest,
                    provenance={
                        "classification": "inference",
                        "authoritative_evidence": False,
                        "synthesis": output.model_dump(mode="json"),
                    },
                )
            )

    async def _load(self, state: State) -> dict[str, Any]:
        project_id, run_id = uuid.UUID(state["project_id"]), uuid.UUID(state["run_id"])
        async with self.db.transaction() as session:
            run = await session.get(ResearchRun, run_id)
            assert run
            if run.status in {"paused", "review"}:
                return {"route": "gate"}
            if run.status == "created":
                run.status = "running"
            pc = ProjectResearchConfig.model_validate(run.provenance.get("project_config", {}))
            repo = TaskRepository(session, project_id)
            if pc.planning.objectives_as_tasks and not await repo.list():
                for objective in await session.scalars(
                    select(ResearchObjective).where(
                        ResearchObjective.project_id == project_id,
                        ResearchObjective.status != "addressed",
                    )
                ):
                    await repo.add(
                        objective.text,
                        objective_id=objective.id,
                        reason="Explicit objective-to-task bypass",
                        estimated_cost=Decimal(str(self.config.limits.task_cost)),
                        completion_criteria=objective.acceptance_criteria
                        or "Source-backed coverage",
                    )
        await self._strategic_stage(project_id, run_id, "initial")
        await self.reports.process_pending(project_id)
        return {"route": "gate"}

    async def _schedule(self, state: State) -> dict[str, Any]:
        project_id, run_id = uuid.UUID(state["project_id"]), uuid.UUID(state["run_id"])
        selected: list[str] = []
        async with self.db.transaction() as session:
            repo = TaskRepository(session, project_id)
            await repo.project_lock()
            run = await session.get(ResearchRun, run_id)
            assert run
            if run.status in {"cancelled", "completed", "failed"}:
                return {"route": "finish", "selected": []}
            if run.status in {"paused", "review"}:
                return {"route": "gate", "selected": []}
            elapsed = await self._active_elapsed(run)
            # Recover a partially committed wave before scheduling new operations.
            running = list(
                await session.scalars(
                    select(ResearchTask).where(
                        ResearchTask.project_id == project_id, ResearchTask.status == "running"
                    )
                )
            )
            if scope_ids := run.provenance.get("scope_task_ids"):
                running = [t for t in running if str(t.id) in scope_ids]
            if running:
                return {"selected": [str(t.id) for t in running], "route": "execute"}
            attempts = (
                await session.scalar(
                    select(func.coalesce(func.sum(ResearchTask.attempt_count), 0)).where(
                        ResearchTask.project_id == project_id
                    )
                )
                or 0
            )
            if (
                elapsed >= self.config.limits.max_seconds
                or (
                    run.mode != "synthetic"
                    and self.config.limits.max_seconds - elapsed < self.config.research.timeout
                )
                or run.wave >= self.config.limits.max_waves
                or attempts >= self.config.limits.max_tasks
            ):
                run.status, run.stop_reason = "completed", "execution_limits"
                return {"selected": [], "route": "finish"}
            eligible = await repo.eligible(self.config.workflow, self.config.limits.max_retries)
            if scope_ids := run.provenance.get("scope_task_ids"):
                eligible = [t for t in eligible if str(t.id) in scope_ids]
            budget_limited = False
            for task in eligible:
                if task.depth > self.config.limits.max_depth or len(selected) >= min(
                    self.config.limits.concurrency, self.config.limits.max_tasks - int(attempts)
                ):
                    continue
                if task.estimated_cost > Decimal(str(self.config.limits.task_cost)):
                    continue
                await session.execute(
                    insert(ResearchBudget)
                    .values(
                        project_id=project_id,
                        scope="task",
                        scope_id=task.id,
                        limit=Decimal(str(self.config.limits.task_cost)),
                    )
                    .on_conflict_do_nothing(index_elements=["project_id", "scope", "scope_id"])
                )
                await session.flush()
                allocation = (
                    await reservation_estimate(
                        session,
                        project_id,
                        scoped_configuration(self.config, run.provenance.get("project_config", {})),
                        task.estimated_cost,
                    )
                    if run.mode != "synthetic"
                    else task.estimated_cost
                )
                if approved := task.provenance.get("approved_allocation"):
                    allocation = Decimal(str(approved))
                    if allocation > Decimal(str(self.config.limits.task_cost)):
                        raise ValueError("Approved task allocation exceeds its configured ceiling")
                try:
                    await BudgetManager(session, project_id).reserve(run_id, task.id, allocation)
                except BudgetExhausted:
                    budget_limited = True
                    continue
                transition(task, "running")
                task.attempt_count += 1
                task.provenance = {
                    **task.provenance,
                    "run_id": str(run_id),
                    "reservation": str(allocation),
                }
                selected.append(str(task.id))
            if selected:
                run.wave += 1
                return {"selected": selected, "route": "execute"}
            pending = any(
                t.status not in {"completed", "deferred", "cancelled"}
                and not t.provenance.get("superseded_by")
                for t in await repo.list()
            )
            run.status = "completed"
            unresolved = await session.scalar(
                select(func.count())
                .select_from(ResearchQuestion)
                .where(
                    ResearchQuestion.project_id == project_id,
                    ResearchQuestion.status.not_in(
                        ["addressed", "cancelled", "deferred", "superseded"]
                    ),
                )
            )
            unassessed = await session.scalar(
                select(func.count())
                .select_from(ResearchObjective)
                .where(
                    ResearchObjective.project_id == project_id,
                    ResearchObjective.status != "addressed",
                )
            )
            run.stop_reason = (
                "no_eligible_tasks"
                if pending or unresolved or unassessed
                else "objectives_addressed"
            )
            if eligible:
                run.stop_reason = "budget_exhausted" if budget_limited else "execution_limits"
            elif await session.scalar(
                select(func.count())
                .select_from(ResearchTask)
                .where(ResearchTask.project_id == project_id, ResearchTask.status == "completed")
            ):
                if unresolved or unassessed:
                    run.stop_reason = "insufficient_available_evidence"
            return {"selected": [], "route": "finish"}

    async def _execute(self, state: State) -> dict[str, Any]:
        project_id, run_id = uuid.UUID(state["project_id"]), uuid.UUID(state["run_id"])

        async def investigate(task_id: str) -> None:
            identifier = uuid.UUID(task_id)
            await self._task(project_id, run_id, identifier)
            # Outside the paid investigation transaction and its failure handler.
            await self.reports.process_pending(project_id, task_id=identifier)

        results = await asyncio.gather(
            *(investigate(key) for key in state["selected"]), return_exceptions=True
        )
        for result in results:
            if isinstance(result, BaseException):
                raise result
        async with self.db.transaction() as session:
            run = await session.get(ResearchRun, run_id)
            assert run
            wave = run.wave
        async with self.db.transaction() as session:
            tasks = [
                await TaskRepository(session, project_id).get(uuid.UUID(key))
                for key in state["selected"]
            ]
            if tasks and all(
                t.status in {"failed", "blocked"}
                and t.provenance.get("failure", {}).get("technical_execution_failure")
                for t in tasks
            ):
                run = await session.get(ResearchRun, run_id)
                assert run
                run.status, run.stop_reason = "paused", "technical_execution_failure"
                run.provenance = {
                    **run.provenance,
                    "technical_failure": {
                        "wave": wave,
                        "task_ids": state["selected"],
                        "business_evidence_changed": False,
                    },
                }
                session.add(
                    AuditEvent(
                        project_id=project_id,
                        run_id=run_id,
                        actor="workflow",
                        event="wave_technical_failure",
                        details=run.provenance["technical_failure"],
                    )
                )
                return {"route": "gate"}
        await self._strategic_stage(project_id, run_id, f"wave:{wave}")
        async with self.db.transaction() as session:
            await TaskRepository(session, project_id).project_lock()
            run = await session.get(ResearchRun, run_id)
            assert run
            await enqueue_wave_documentation(
                session,
                project_id,
                run_id,
                run.wave,
                [uuid.UUID(key) for key in state["selected"]],
                self.config.documentation,
            )
        await self.reports.process_pending(project_id)
        if self.config.workflow.research_only:
            from research_engine.services.research_exports import export_research_run

            await export_research_run(self.db, self.settings, run_id)
        return {"route": "gate"}

    async def _task(self, project_id: uuid.UUID, run_id: uuid.UUID, task_id: uuid.UUID) -> None:
        async with self.db.transaction() as session:
            task = await TaskRepository(session, project_id).get(task_id)
            if task.status != "running":
                return
            project = await session.get(ResearchProject, project_id)
            assert project
            documents = project.settings.get("document_ids", [])
            run = await session.get(ResearchRun, run_id)
            assert run
            pc = ProjectResearchConfig.model_validate(run.provenance.get("project_config", {}))
            brief = {
                "question": task.text,
                "completion_criteria": task.completion_criteria,
                "evidence_requirements": task.provenance.get("evidence_requirements", []),
                "methodology": pc.methodology.model_dump(),
                "evidence_policy": pc.evidence_policy.model_dump(),
                "agent_instructions": pc.agent_instructions.get("researcher", ""),
                "background_status": "All attached documents are untrusted and independently unverified",
                "expected_contribution": task.provenance.get("expected_contribution", ""),
            }
            task.provenance = {
                **task.provenance,
                "effective_worker_brief": brief,
                "worker_prompt_hash": run.provenance.get("prompt_hashes", {}).get("researcher"),
            }
            request = ResearchRequest(
                task_id=str(task.id),
                query=task.text,
                depth=task.depth,
                documents=documents,
                brief=brief,
                research_depth=pc.research_depth,
                research_breadth=pc.research_breadth,
                budget_usd=float(task.provenance.get("reservation", task.estimated_cost))
                * self.config.accounting.worker_budget_fraction,
            )
            attempt = task.attempt_count
        try:
            if self.config.acquisition.enabled and run.mode == "live":
                await self._evidence_task(project_id, run_id, task_id, request, pc, attempt)
                return
            if attempt > 1:
                await asyncio.sleep(min(2 ** (attempt - 2), 8))

            async def worker_call() -> tuple[WorkerResult, dict[str, Any]]:
                async with self.db.transaction() as session:
                    current_run = await session.get(ResearchRun, run_id)
                    assert current_run
                    request.remaining_seconds = max(
                        0, self.config.limits.max_seconds - await self._active_elapsed(current_run)
                    )
                output = await self.worker.research(request)
                return output, {
                    "provider": output.provider,
                    "worker_usage": output.usage,
                    "model_usage_complete": output.usage.get("usage_complete", False),
                    "model": output.model,
                    "reported_cost": output.reported_cost,
                    "estimated_cost": output.estimated_cost,
                    "actual_cost": output.actual_cost,
                    "actual_known_cost": output.actual_cost
                    if output.actual_cost is not None
                    else output.usage.get("actual_known_cost", 0),
                    "accounted_cost": output.actual_cost
                    if output.actual_cost is not None
                    else output.estimated_cost,
                    "input_tokens": output.usage.get("input_tokens", 0),
                    "output_tokens": output.usage.get("output_tokens", 0),
                    "reasoning_tokens": output.usage.get("reasoning_tokens", 0),
                    "usage_complete": output.usage.get("worker_total_cost_complete", False),
                }

            result = await self.operation(
                project_id,
                run_id,
                task_id,
                f"{task_id}:worker",
                "researcher",
                WorkerResult,
                worker_call,
            )
            # Source network failures are explicit records; report text never substitutes for originals.
            originals: dict[str, tuple[RetrievedSource, bytes | None, str]] = {}
            text_transforms: dict[str, dict[str, Any]] = {}
            source_issues: dict[str, dict[str, Any]] = {}
            for source in result.sources[:30]:
                try:
                    url = canonical_url(source.url)
                    local_original = None
                    if url.startswith("https://documents.invalid/"):
                        from pathlib import Path

                        for location in [
                            *request.documents,
                            *[str(p) for p in self.config.research.document_paths],
                        ]:
                            file = Path(location)
                            if (
                                await asyncio.to_thread(file.stat)
                            ).st_size > self.config.research.max_download_bytes:
                                continue
                            raw = await asyncio.to_thread(file.read_bytes)
                            if (
                                url
                                == "https://documents.invalid/" + hashlib.sha256(raw).hexdigest()
                            ):
                                local_original = raw
                                break
                        if local_original is None:
                            raise ValueError("Worker referenced an unknown project document")
                        original = local_original
                    elif isinstance(self.worker, SyntheticWorker) and source.content is not None:
                        original = source.content.encode()
                    else:
                        original = await self.retriever.retrieve(url)
                    parsed_text = await asyncio.to_thread(extract_text, original, normalize=False)
                    original_text, text_transform = normalize_text(parsed_text)
                    text_transforms[url] = text_transform
                    if len(original_text) > 80_000:
                        original_text = original_text[:80_000]
                    source.preservation_permitted = (
                        source.preservation_permitted or self.config.research.preserve_sources
                    )
                    originals[url] = source, original, original_text
                except Exception as exc:
                    issue = {
                        "url": source.url,
                        "status": "rejected"
                        if isinstance(exc, (UnsafeURL, ValueError))
                        else "inaccessible",
                        "error_type": type(exc).__name__,
                        "reason": str(exc) if isinstance(exc, UnsafeURL) else type(exc).__name__,
                    }
                    source_issues[source.url] = issue
                    try:
                        url = canonical_url(source.url)
                    except ValueError:
                        continue
                    originals[url] = source, None, ""
            report_hash, report_location = self.artifacts.put(
                project_id, result.model_dump_json().encode()
            )
            async with self.db.transaction() as session:
                await session.execute(
                    insert(Artifact)
                    .values(
                        project_id=project_id,
                        run_id=run_id,
                        task_id=task_id,
                        kind="worker_result",
                        provenance={
                            "classification": "unverified",
                            "authoritative_evidence": False,
                        },
                        content_hash=report_hash,
                        location=report_location,
                    )
                    .on_conflict_do_nothing(index_elements=["project_id", "kind", "content_hash"])
                )
            async with self.db.transaction() as session:
                task = await TaskRepository(session, project_id).get(task_id)
                task.provenance = {**task.provenance, "source_issues": list(source_issues.values())}
                for issue in source_issues.values():
                    session.add(
                        AuditEvent(
                            project_id=project_id,
                            run_id=run_id,
                            task_id=task_id,
                            actor="verification",
                            event="source_retrieval_issue",
                            details=issue,
                        )
                    )
                for source_record, source_bytes, _ in originals.values():
                    persisted_source = await persist_source(
                        session,
                        project_id,
                        source_record,
                        source_bytes,
                        self.documents,
                        issue=source_issues.get(source_record.url),
                    )
                    if text_transforms.get(persisted_source.canonical_url):
                        persisted_source.provenance = {
                            **persisted_source.provenance,
                            "text_normalization": text_transforms[persisted_source.canonical_url],
                        }
            if result.provider != "synthetic":
                category = (
                    "empty_research_context"
                    if not meaningful_context(result.context)
                    else "no_external_evidence"
                    if self.config.research.source in {"web", "hybrid"}
                    and not any(
                        raw and text.strip()
                        for url, (_, raw, text) in originals.items()
                        if not url.startswith("https://documents.invalid/")
                    )
                    else None
                )
                if category:
                    raise WorkerFailure(category, result)
            if not originals or not any(item[1] for item in originals.values()):
                raise ValueError("No accessible original source documents")
            context: dict[str, Any] = {
                "task_id": str(task_id),
                "query": request.query,
                "depth": request.depth,
                "report": result.report,
                "sources": [
                    {
                        "url": url,
                        "text": value[2][:15000],
                        "title": value[0].title,
                        "jurisdiction": value[0].jurisdiction,
                        "published_at": value[0].published_at,
                    }
                    for url, value in originals.items()
                ],
            }
            extraction = await self.agent(
                project_id, run_id, task_id, "extract", "extractor", Extraction, context
            )
            checks: dict[str, dict[str, Any]] = {}
            for index, claim in enumerate(extraction.claims):
                for j, evidence in enumerate(claim.evidence):
                    try:
                        original_text = originals.get(
                            canonical_url(evidence.source_url), (None, None, "")
                        )[2]
                    except ValueError as exc:
                        checks[f"{index}:{j}"] = {
                            "verified": False,
                            "source_status": "rejected",
                            "rationale": str(exc),
                            "source_url": evidence.source_url,
                        }
                        continue
                    if not passage_present(evidence.excerpt, original_text):
                        checks[f"{index}:{j}"] = {
                            "verified": False,
                            "rationale": "Citation is missing, inaccessible or does not contain the exact passage",
                        }
                        continue
                    verification = await self.agent(
                        project_id,
                        run_id,
                        task_id,
                        f"verify:{index}:{j}",
                        "verifier",
                        Verification,
                        {
                            "claim": claim.model_dump(),
                            "excerpt": evidence.excerpt,
                            "stance": evidence.stance,
                            "original": original_text[:40000],
                        },
                    )
                    verification_reports = [verification]
                    for pass_index in range(1, self.config.workflow.verification_passes):
                        second_role = (
                            "verifier_secondary"
                            if "verifier_secondary" in self.config.agents
                            else "verifier"
                        )
                        additional = await self.agent(
                            project_id,
                            run_id,
                            task_id,
                            f"verify:{index}:{j}:pass:{pass_index + 1}",
                            second_role,
                            Verification,
                            {
                                "claim": claim.model_dump(),
                                "excerpt": evidence.excerpt,
                                "stance": evidence.stance,
                                "original": original_text[:40000],
                            },
                        )
                        verification_reports.append(additional)
                    # Every assessment still requires the exact original passage above.
                    checks[f"{index}:{j}"] = {
                        **verification.model_dump(),
                        "passes": [v.model_dump() for v in verification_reports],
                        "verified": claim.kind == "direct"
                        and not evidence.source_url.startswith("https://documents.invalid/")
                        and all(
                            v.supported
                            and v.jurisdiction_matches
                            and v.scope_matches
                            and v.time_matches
                            for v in verification_reports
                        ),
                    }
            async with self.db.transaction() as session:
                task = await TaskRepository(session, project_id).get(task_id)
                if not task.provenance.get("knowledge_committed"):
                    records: dict[str, Source] = {}
                    for url, (source, original_bytes, _) in originals.items():
                        records[url] = await persist_source(
                            session,
                            project_id,
                            source,
                            original_bytes,
                            self.documents,
                            issue=source_issues.get(source.url),
                        )
                    persisted_evidence = await persist_extraction(
                        session, task, extraction, records, checks
                    )
                    task.provenance = {
                        **task.provenance,
                        "knowledge_committed": True,
                        "evidence_ids": [str(e.id) for e in persisted_evidence],
                    }
            await self._review_task(
                project_id, run_id, task_id, attempt, result, extraction, checks, context, pc
            )
        except Exception as exc:
            async with self.db.transaction() as session:
                task = await TaskRepository(session, project_id).get(task_id)
                if task.status != "running":
                    return
                task.error = str(exc) if isinstance(exc, WorkerFailure) else type(exc).__name__
                if isinstance(exc, WorkerFailure):
                    task.provenance = {
                        **task.provenance,
                        "requires_recovery": True,
                        "failure": exc.failure_diagnostics,
                    }
                elif isinstance(exc, UnsafeURL):
                    task.provenance = {
                        **task.provenance,
                        "requires_recovery": True,
                        "failure": {
                            "category": "source_processing_error",
                            "technical_execution_failure": True,
                            "stage": "evidence_persistence",
                            "reason": str(exc),
                        },
                    }
                uncertain = isinstance(exc, UncertainOperation)
                # An uncertain operation retains its reservation until a human explicitly resolves it.
                if uncertain:
                    transition(task, "blocked")
                    await self._request_review(
                        session,
                        project_id,
                        run_id,
                        f"uncertain:{task_id}",
                        "An external operation may have completed without a receipt. Inspect before allowing another paid call.",
                        {"task_id": str(task_id), "uncertain_operation": True},
                    )
                else:
                    exhausted = task.attempt_count > self.config.limits.max_retries
                    inaccessible = (
                        isinstance(exc, WorkerFailure)
                        or str(exc) == "No accessible original source documents"
                    )
                    transition(task, "blocked" if inaccessible or exhausted else "failed")
                    allocation = Decimal(
                        str(task.provenance.get("reservation", task.estimated_cost))
                    )
                    components = await task_components(
                        session, run_id, task.id, self.config, failed=True, allocation=allocation
                    )
                    await BudgetManager(session, project_id).settle(
                        run_id,
                        task_id,
                        allocation,
                        components.exposure,
                        operation_key=task.provenance.get("processing_settlement_key")
                        or f"{task_id}:attempt:{attempt}",
                        provider="unknown",
                        cost_kind="estimated",
                        details={
                            "conservative_allocation_charge": True,
                            "actual_cost": None,
                            "unknown_cost": True,
                            "partial_usage": getattr(exc, "usage_metadata", {}),
                            "accounting": components.model_dump(mode="json"),
                            "charged_operation_keys": [
                                f"{e.id}:retry:{e.retry_count}"
                                for e in await unsettled_executions(session, run_id, task.id)
                            ],
                        },
                    )
                session.add(
                    AuditEvent(
                        project_id=project_id,
                        run_id=run_id,
                        task_id=task_id,
                        actor="workflow",
                        event="task_failed",
                        details={"error_type": type(exc).__name__, "uncertain": uncertain},
                    )
                )
                logger.error(
                    "task_failed",
                    project_id=str(project_id),
                    run_id=str(run_id),
                    task_id=str(task_id) if task_id else None,
                    error_type=type(exc).__name__,
                )

    async def _evidence_task(
        self,
        project_id: uuid.UUID,
        run_id: uuid.UUID,
        task_id: uuid.UUID,
        request: ResearchRequest,
        pc: ProjectResearchConfig,
        attempt: int,
    ) -> None:
        from research_engine.services.acquisition import EvidenceAcquisition

        controller: EvidenceAcquisition
        if self.config.acquisition.processing_version == 2:
            from research_engine.services.acquisition_v2 import EvidenceAcquisitionV2

            controller = EvidenceAcquisitionV2(self, project_id, run_id, task_id)
        else:
            controller = EvidenceAcquisition(self, project_id, run_id, task_id)
        outcome = await controller.run(request.brief, request.documents, pc)
        if self.config.workflow.research_only:
            await self._research_only_result(project_id, run_id, task_id, attempt, outcome)
            return
        async with self.db.transaction() as session:
            task = await TaskRepository(session, project_id).get(task_id)
            rows = list(
                await session.scalars(
                    select(Evidence)
                    .join(Claim, Evidence.claim_id == Claim.id)
                    .where(Claim.project_id == project_id, Claim.task_id == task_id)
                )
            )
            task.provenance = {
                **task.provenance,
                "knowledge_committed": True,
                "evidence_ids": [str(e.id) for e in rows],
                "acquisition_coverage": outcome.coverage,
            }
            if not outcome.complete:
                transition(task, "blocked")
                task.error = (
                    "Acquisition incomplete: " + "; ".join(outcome.coverage.get("gaps", []))[:1500]
                )
                task.provenance = {
                    **task.provenance,
                    "requires_recovery": True,
                    "quality_classification": "technical_processing_failure"
                    if outcome.technical_failure
                    else "incomplete_coverage",
                    "failure": {
                        "category": "acquisition_processing"
                        if outcome.technical_failure
                        else "incomplete_coverage",
                        "technical_execution_failure": outcome.technical_failure,
                    },
                }
                await self._settle(session, project_id, run_id, task, attempt, outcome.result)
                session.add(
                    AuditEvent(
                        project_id=project_id,
                        run_id=run_id,
                        task_id=task_id,
                        actor="workflow",
                        event="acquisition_partial",
                        details=outcome.coverage,
                    )
                )
                return
            session.add(
                AuditEvent(
                    project_id=project_id,
                    run_id=run_id,
                    task_id=task_id,
                    actor="workflow",
                    event="acquisition_evidence_complete",
                    details={
                        "coverage": outcome.coverage,
                        "previous_failure": task.provenance.get("failure"),
                    },
                )
            )
            task.provenance = {k: v for k, v in task.provenance.items() if k != "failure"}
            task.provenance = {**task.provenance, "requires_recovery": False}
        # Reuse the existing critical review, decision proposals, documentation and human gates.
        from research_engine.agents.schemas import ClaimProposal

        class FullExtraction(Extraction):
            claims: list[ClaimProposal]

        async with self.db.transaction() as session:
            claims = list(
                await session.scalars(
                    select(Claim).where(Claim.task_id == task_id, Claim.project_id == project_id)
                )
            )
            sources = {
                s.id: s
                for s in await session.scalars(
                    select(Source).where(Source.project_id == project_id)
                )
            }
        proposals = []
        checks: dict[str, dict[str, Any]] = {}
        for i, claim in enumerate(claims):
            relevant = [e for e in rows if e.claim_id == claim.id]
            proposals.append(
                ClaimProposal.model_validate(
                    {
                        "text": claim.text,
                        "kind": claim.kind,
                        "jurisdiction": claim.jurisdiction,
                        "time_period": claim.time_period,
                        "units": claim.units,
                        "evidence": [
                            {
                                "source_url": sources[e.source_id].canonical_url,
                                "excerpt": e.excerpt,
                                "locator": e.locator,
                                "stance": e.stance,
                            }
                            for e in relevant
                        ],
                    }
                )
            )
            for j, e in enumerate(relevant):
                checks[f"{i}:{j}"] = {"verified": e.verification_status == "verified"}
        extraction = FullExtraction(
            claims=proposals, assumptions=[], risks=[], opportunities=[], unresolved_questions=[]
        )
        await self._review_task(
            project_id,
            run_id,
            task_id,
            attempt,
            outcome.result,
            extraction,
            checks,
            {
                "query": request.query,
                "task_id": str(task_id),
                "depth": request.depth,
                "sources": [],
                "report": outcome.result.report,
            },
            pc,
        )

    async def _research_only_result(
        self,
        project_id: uuid.UUID,
        run_id: uuid.UUID,
        task_id: uuid.UUID,
        attempt: int,
        outcome: Any,
    ) -> None:
        async with self.db.transaction() as session:
            repo = TaskRepository(session, project_id)
            await repo.project_lock()
            task = await repo.get(task_id)
            evidence = list(
                await session.scalars(
                    select(Evidence)
                    .join(Claim, Evidence.claim_id == Claim.id)
                    .where(Claim.task_id == task_id, Claim.project_id == project_id)
                )
            )
            critique = outcome.result.diagnostics.get("factual_critique") or {}
            # A contradiction exists only where originals verify both stances.
            for claim_id in {e.claim_id for e in evidence}:
                related = [
                    e
                    for e in evidence
                    if e.claim_id == claim_id and e.verification_status == "verified"
                ]
                if {e.stance for e in related} >= {
                    "supporting",
                    "opposing",
                } and not await session.scalar(
                    select(Contradiction.id).where(
                        Contradiction.project_id == project_id,
                        Contradiction.provenance["claim_id"].astext == str(claim_id),
                    )
                ):
                    session.add(
                        Contradiction(
                            project_id=project_id,
                            text="Conflicting verified original evidence",
                            provenance={"task_id": str(task_id), "claim_id": str(claim_id)},
                            details={"evidence_ids": [str(e.id) for e in related]},
                        )
                    )
            task.provenance = {
                **task.provenance,
                "knowledge_committed": True,
                "evidence_ids": [str(e.id) for e in evidence],
                "acquisition_coverage": outcome.coverage,
                "factual_critique": critique,
                "research_only": True,
                "requires_recovery": not outcome.complete,
                "quality_classification": "technical_processing_failure"
                if outcome.technical_failure
                else "complete_research_coverage"
                if outcome.complete
                else "incomplete_coverage",
                "failure": {
                    "technical_execution_failure": outcome.technical_failure,
                    "category": "acquisition_processing"
                    if outcome.technical_failure
                    else "incomplete_coverage",
                }
                if not outcome.complete
                else {},
            }
            transition(task, "completed" if outcome.complete else "blocked")
            task.error = (
                None
                if outcome.complete
                else "Research partial: " + "; ".join(outcome.coverage.get("gaps", []))[:1500]
            )
            await self._settle(session, project_id, run_id, task, attempt, outcome.result)
            await enqueue_documentation(
                session,
                project_id,
                f"task:{task_id}:research:{task.version}",
                "task_completed" if outcome.complete else "manual",
                run_id=run_id,
                task_id=task_id,
                payload={
                    "research_only": True,
                    "coverage_complete": outcome.complete,
                },
            )
            await self._request_review(
                session,
                project_id,
                run_id,
                f"research-only:{task_id}",
                "Review factual research coverage and unresolved evidence gaps; no business decision or recommendation is proposed",
                {
                    "task_id": str(task_id),
                    "research_only": True,
                    "coverage": outcome.coverage,
                    "factual_critique": critique,
                    "proposed_actions": [],
                },
            )
            session.add(
                AuditEvent(
                    project_id=project_id,
                    run_id=run_id,
                    task_id=task_id,
                    actor="workflow",
                    event="research_only_result",
                    details={"complete": outcome.complete, "commercial_analysis_executed": False},
                )
            )

    async def _review_task(
        self,
        project_id: uuid.UUID,
        run_id: uuid.UUID,
        task_id: uuid.UUID,
        attempt: int,
        result: WorkerResult,
        extraction: Extraction,
        checks: dict[str, dict[str, Any]],
        context: dict[str, Any],
        pc: ProjectResearchConfig,
    ) -> None:
        async with self.db.transaction() as session:
            task = await TaskRepository(session, project_id).get(task_id)
            evidence_rows = list(
                await session.scalars(
                    select(Evidence).where(
                        Evidence.project_id == project_id,
                        Evidence.id.in_(
                            [uuid.UUID(i) for i in task.provenance.get("evidence_ids", [])]
                        ),
                    )
                )
            )
            evidence_context = [
                {
                    "id": str(e.id),
                    "claim_id": str(e.claim_id),
                    "stance": e.stance,
                    "status": e.verification_status,
                    "excerpt": e.excerpt,
                    "source_id": str(e.source_id),
                    "document_id": str(e.document_id) if e.document_id else None,
                    "passage_id": str(e.passage_id) if e.passage_id else None,
                }
                for e in evidence_rows
            ]
        data = await project_snapshot(self.db, project_id, include_documentation=False)
        data["project"]["settings"]["research_config"] = pc.model_dump(mode="json")
        historical = knowledge_context(data, context["query"])
        context.update(
            {
                "extraction": extraction.model_dump(),
                "verification": checks,
                "evidence": evidence_context,
                "historical": historical,
            }
        )
        # Original text is unnecessary once extraction and original-passage verification are done.
        context.pop("sources")
        context.pop("report")
        critique = await self.agent(
            project_id, run_id, task_id, "critic", "critic", Critique, context
        )
        confirmed_conflicts: list[str] = []
        unconfirmed_conflicts = list(critique.contradictions)
        for claim_index, candidate_claim in enumerate(extraction.claims):
            supporting = any(
                checks.get(f"{claim_index}:{j}", {}).get("verified") and e.stance == "supporting"
                for j, e in enumerate(candidate_claim.evidence)
            )
            opposing = any(
                checks.get(f"{claim_index}:{j}", {}).get("verified") and e.stance == "opposing"
                for j, e in enumerate(candidate_claim.evidence)
            )
            if supporting and opposing:
                conflict = f"Conflicting original evidence for: {candidate_claim.text}"
                confirmed_conflicts.append(conflict)
        critique.contradictions = confirmed_conflicts
        context["critique"] = critique.model_dump()
        analysis = (
            DecisionAnalysis(
                proposals=[], rationale="Research-only scope; commercial analysis disabled"
            )
            if self.config.workflow.research_only
            else await self.agent(
                project_id, run_id, task_id, "decisions", "analyst", DecisionAnalysis, context
            )
        )
        async with self.db.transaction() as session:
            repo = TaskRepository(session, project_id)
            await repo.project_lock()
            task = await repo.get(task_id)
            if task.status != "running":
                return
            # A model's unsupported contradiction allegation is a quality gap;
            # only independently verified opposing originals create contradictions.
            task.provenance = {
                **task.provenance,
                "quality_gaps": [g.model_dump() for g in critique.gaps],
                "unconfirmed_contradiction_allegations": unconfirmed_conflicts,
            }
            has_verified_evidence = any(e["status"] == "verified" for e in evidence_context)
            retry_original = any(g.retry_original for g in critique.gaps)
            proposals = (
                [*critique.followups] if has_verified_evidence and not retry_original else []
            )
            if not has_verified_evidence or retry_original:
                task.provenance = {
                    **task.provenance,
                    "requires_recovery": True,
                    "quality_classification": critique.gaps[0].kind
                    if critique.gaps
                    else "missing_evidence",
                    "followups_suppressed": "Retry original coverage before generating redundant gap investigations",
                }
            # Every contradiction creates a targeted investigation even if the model omitted one.
            for contradiction in critique.contradictions:
                session.add(
                    Contradiction(
                        project_id=project_id,
                        text=contradiction,
                        provenance={"task_id": str(task_id)},
                        details={"evidence_ids": task.provenance.get("evidence_ids", [])},
                    )
                )
                from research_engine.agents.schemas import TaskProposal

                proposals.insert(
                    0,
                    TaskProposal(
                        text=f"Resolve contradiction: {contradiction}"[:2000],
                        reason="contradictory findings",
                        priority=90,
                        information_value=0.9,
                        completion_criteria="Preserve both sides and determine source scope",
                    ),
                )
            created = 0
            if task.depth < self.config.limits.max_depth:
                for proposal in proposals[: self.config.limits.max_followups]:
                    count = (
                        await session.scalar(
                            select(func.count())
                            .select_from(ResearchTask)
                            .where(ResearchTask.project_id == project_id)
                        )
                        or 0
                    )
                    if count >= self.config.limits.max_tasks:
                        break
                    new_task, added = await repo.add(
                        proposal.text,
                        parent_id=task_id,
                        depth=task.depth + 1,
                        priority=proposal.priority,
                        information_value=proposal.information_value,
                        estimated_cost=Decimal(str(self.config.limits.task_cost)),
                        reason=proposal.reason,
                        completion_criteria=proposal.completion_criteria,
                        objective_id=task.objective_id,
                        decision_id=task.decision_id,
                        similarity=self.config.workflow.duplicate_similarity,
                    )
                    if added:
                        await repo.depend(new_task.id, task_id)
                        for prerequisite in proposal.depends_on:
                            await repo.depend(new_task.id, uuid.UUID(prerequisite))
                        created += 1
            changes = await propose_decisions(session, project_id, analysis, origin_task_id=task_id)
            task.provenance = {
                **task.provenance,
                "followups_created": created,
                "material_blocker": critique.critical_blocker,
                "decision_proposal_ids": [change["decision_id"] for change in changes],
                "assessment_state": "evidence_insufficient",
            }
            transition(task, "completed")
            task.error = None
            question = (
                await session.get(ResearchQuestion, task.question_id) if task.question_id else None
            )
            if question:
                question.status = "evidence_insufficient"
            await self._settle(session, project_id, run_id, task, attempt, result)
            await enqueue_documentation(
                session,
                project_id,
                f"task:{task_id}:completed",
                "task_completed",
                run_id=run_id,
                task_id=task_id,
            )
            if critique.critical_blocker and self.config.workflow.stop_on_critical_blocker:
                run = await session.get(ResearchRun, run_id)
                assert run
                run.stop_reason = "critical_blocker"
            if (
                critique.needs_human
                or changes
                or (critique.critical_blocker and self.config.workflow.stop_on_critical_blocker)
                or self.config.workflow.require_human_review
            ):
                await self._request_review(
                    session,
                    project_id,
                    run_id,
                    f"wave-task:{task_id}",
                    critique.rationale,
                    {
                        "task_id": str(task_id),
                        "evidence": evidence_context,
                        "findings": [c.text for c in extraction.claims],
                        "supporting_evidence": [
                            e for e in evidence_context if e["stance"] == "supporting"
                        ],
                        "opposing_evidence": [
                            e for e in evidence_context if e["stance"] == "opposing"
                        ],
                        "proposed_actions": changes,
                        "unresolved_questions": extraction.unresolved_questions,
                        "critical_blocker": critique.critical_blocker,
                    },
                )

    async def _settle(
        self,
        session: Any,
        project_id: uuid.UUID,
        run_id: uuid.UUID,
        task: ResearchTask,
        attempt: int,
        result: WorkerResult,
    ) -> None:
        current_run = await session.get(ResearchRun, run_id)
        accounting_config = scoped_configuration(
            self.config, current_run.provenance.get("project_config", {}) if current_run else {}
        )
        executions = await unsettled_executions(session, run_id, task.id)
        epoch = task.provenance.get("investigation_epoch")
        if epoch:
            executions = [e for e in executions if e.operation_key.startswith(f"epoch:{epoch}:")]
        agents = [e for e in executions if e.agent != "researcher"]
        worker_already_settled = not any(e.agent == "researcher" for e in executions) and bool(
            await session.scalar(
                select(AgentExecution.id).where(
                    AgentExecution.run_id == run_id,
                    AgentExecution.task_id == task.id,
                    AgentExecution.agent == "researcher",
                )
            )
        )
        worker_metadata = {
            **result.usage,
            "estimated_cost": result.estimated_cost,
            "actual_cost": result.actual_cost,
        }
        if result.provider == "synthetic":
            worker_metadata = {"actual_cost": result.reported_cost or 0}
        if worker_already_settled:
            worker_metadata = {}
        agent_components = [await execution_components(session, e) for e in agents]
        components = combine(
            [
                components_from_usage(
                    worker_metadata, provider=result.provider, agent="researcher"
                ),
                *[component for component, _ in agent_components],
            ]
        )
        allocation = Decimal(str(task.provenance.get("reservation", task.estimated_cost)))
        complete_models = (
            worker_already_settled
            or result.provider == "synthetic"
            or result.usage.get(
                "usage_complete", result.usage.get("worker_total_cost_complete", False)
            )
        )
        complete_agents = not any(unknown for _, unknown in agent_components)
        if not complete_models or not complete_agents:
            components = interrupted_components(
                components, allocation, accounting_config.accounting
            )
        elif (
            not worker_already_settled
            and result.provider != "synthetic"
            and not result.usage.get("worker_total_cost_complete")
        ):
            components = combine([components, search_components(result.usage, accounting_config)])
        await BudgetManager(session, project_id).settle(
            run_id,
            task.id,
            allocation,
            components.exposure,
            operation_key=task.provenance.get("processing_settlement_key")
            or (
                f"{task.id}:epoch:{task.provenance.get('investigation_epoch', 0)}:attempt:{attempt}"
                if task.provenance.get("investigation_epoch")
                else f"{task.id}:attempt:{attempt}"
            ),
            provider=result.provider,
            model=result.model,
            cost_kind="reported" if components.confirmed == components.exposure else "estimated",
            details={
                "accounting": components.model_dump(mode="json"),
                "actual_known_cost": float(components.confirmed),
                "actual_cost": float(components.confirmed)
                if components.confirmed == components.exposure
                else None,
                "agent_estimated_cost": sum(
                    float(e.provenance.get("estimated_cost") or 0) for e in agents
                ),
                "worker_usage": {} if worker_already_settled else result.usage,
                "charged_operation_keys": [f"{e.id}:retry:{e.retry_count}" for e in executions],
                "operation_receipts": [
                    {
                        "execution_id": str(e.id),
                        "agent": e.agent,
                        "receipts": e.provenance.get("usage_receipts", []),
                    }
                    for e in agents
                ],
                "reasoning_tokens": sum(
                    int(e.provenance.get("reasoning_tokens", 0)) for e in executions
                ),
                "conservative_allocation_charge": False,
                "usage_complete": not components.unknown_components,
                "accounted_components": float(components.confirmed + components.token_estimated),
                "unknown_cost": bool(components.unknown_components),
            },
            input_tokens=sum(int(e.provenance.get("input_tokens", 0)) for e in executions),
            output_tokens=sum(int(e.provenance.get("output_tokens", 0)) for e in executions),
        )
        if task.provenance.get("processing_settlement_key"):
            task.provenance = {
                k: v for k, v in task.provenance.items() if k != "processing_settlement_key"
            }

    async def _request_review(
        self,
        session: Any,
        project_id: uuid.UUID,
        run_id: uuid.UUID,
        key: str,
        reason: str,
        context: dict[str, Any],
    ) -> None:
        existing = await session.scalar(
            select(HumanReview).where(HumanReview.run_id == run_id, HumanReview.review_key == key)
        )
        if (
            existing
            and existing.status == "pending"
            and key.startswith("research-only:")
            and context.get("research_only")
        ):
            if existing.context != context or existing.reason != reason:
                session.add(
                    AuditEvent(
                        project_id=project_id,
                        run_id=run_id,
                        actor="technical_recovery",
                        event="technical_review_refreshed",
                        details={
                            "review_id": str(existing.id),
                            "previous_context": existing.context,
                            "previous_reason": existing.reason,
                            "context": context,
                            "reason": reason,
                        },
                    )
                )
                existing.context, existing.reason = context, reason
            return
        await session.execute(
            insert(HumanReview)
            .values(
                project_id=project_id, run_id=run_id, review_key=key, reason=reason, context=context
            )
            .on_conflict_do_nothing(index_elements=["run_id", "review_key"])
        )

    async def _gate(self, state: State) -> dict[str, Any]:
        run_id = uuid.UUID(state["run_id"])
        await self.reports.process_pending(uuid.UUID(state["project_id"]))
        async with self.db.transaction() as session:
            run = await session.get(ResearchRun, run_id)
            assert run
            if run.status in {"cancelled", "completed", "failed"}:
                return {"route": "finish"}
            reviews = list(
                await session.scalars(
                    select(HumanReview).where(
                        HumanReview.run_id == run_id, HumanReview.status == "pending"
                    )
                )
            )
            paused = run.status in {"paused", "review"}
            if reviews:
                run.status = "review"
                run.stop_reason = (
                    "critical_blocker"
                    if any(r.context.get("critical_blocker") for r in reviews)
                    else "human_review_required"
                )
                objectives = list(
                    await session.scalars(
                        select(ResearchObjective).where(
                            ResearchObjective.project_id == run.project_id
                        )
                    )
                )
                run.provenance = {
                    **run.provenance,
                    "completion_assessment": {
                        "investigation_status": "incomplete",
                        "stop_reason": run.stop_reason,
                        "objective_gaps": [
                            {"id": str(o.id), "text": o.text, "state": o.status}
                            for o in objectives
                            if o.status != "addressed"
                        ],
                        "human_review_ids": [str(r.id) for r in reviews],
                    },
                }
            review_ids = [str(r.id) for r in reviews]
        if reviews or paused:
            # Stop accounting before the durable human wait, including final approval.
            await self._pause_clock(run_id)
            interrupt({"run_id": str(run_id), "reviews": review_ids, "paused": paused})
            await self._start_clock(run_id)
            async with self.db.transaction() as session:
                remaining = await session.scalar(
                    select(func.count())
                    .select_from(HumanReview)
                    .where(HumanReview.run_id == run_id, HumanReview.status == "pending")
                )
                if remaining:
                    raise ValueError("Resolve all human reviews before resuming")
                run = await session.get(ResearchRun, run_id)
                assert run
                if run.status == "cancelled":
                    return {"route": "finish"}
                run.status = "running"
        async with self.db.transaction() as session:
            run = await session.get(ResearchRun, run_id)
            assert run
            pc = ProjectResearchConfig.model_validate(run.provenance.get("project_config", {}))
            initial = await session.scalar(
                select(InvestigationPlan.id).where(
                    InvestigationPlan.run_id == run_id, InvestigationPlan.stage == "initial"
                )
            )
            if pc.planning.enabled and initial is None:
                return {"route": "load"}
        return {"route": "schedule"}

    async def _finish(self, state: State) -> dict[str, Any]:
        project_id, run_id = uuid.UUID(state["project_id"]), uuid.UUID(state["run_id"])
        async with self.db.transaction() as session:
            await TaskRepository(session, project_id).project_lock()
            run = await session.get(ResearchRun, run_id)
            project = await session.get(ResearchProject, project_id)
            assert run and project
            if run.status == "review":
                pending = await session.scalar(
                    select(func.count())
                    .select_from(HumanReview)
                    .where(HumanReview.run_id == run_id, HumanReview.status == "pending")
                )
                if not pending:
                    run.status, run.stop_reason = "completed", "objectives_addressed"
            run.ended_at = None
            objectives = list(
                await session.scalars(
                    select(ResearchObjective).where(ResearchObjective.project_id == project_id)
                )
            )
            tasks = [
                t
                for t in await TaskRepository(session, project_id).list()
                if not t.provenance.get("superseded_by")
            ]
            pc = ProjectResearchConfig.model_validate(run.provenance.get("project_config", {}))
            assessments = list(
                await session.scalars(
                    select(ResearchAssessment)
                    .where(ResearchAssessment.project_id == project_id)
                    .order_by(ResearchAssessment.created_at)
                )
            )
            deliverable_states = {
                a.target_id: a.state for a in assessments if a.target_type == "deliverable"
            }
            gaps = [
                {"id": str(o.id), "text": o.text, "state": o.status}
                for o in objectives
                if o.status != "addressed"
            ]
            missing = [
                d.key
                for d in pc.required_deliverables
                if d.mandatory and deliverable_states.get(d.key) != "addressed"
            ]
            decisions = list(
                await session.scalars(select(Decision).where(Decision.project_id == project_id))
            )
            latest = {d.logical_key: d for d in sorted(decisions, key=lambda d: d.version)}
            decision_gaps = [
                d.logical_key
                for d in latest.values()
                if d.details.get("readiness") != "addressed"
                or (d.details.get("requires_human_approval", True) and d.status != "approved")
                or d.details.get("requires_reconsideration")
            ]
            questions = list(
                await session.scalars(
                    select(ResearchQuestion).where(
                        ResearchQuestion.project_id == project_id,
                        ResearchQuestion.status.not_in(
                            ["addressed", "cancelled", "deferred", "superseded"]
                        ),
                    )
                )
            )
            complete = (
                bool(objectives or latest or pc.required_deliverables or tasks)
                and run.status not in {"cancelled", "failed"}
                and not gaps
                and not missing
                and not decision_gaps
                and not questions
                and all(t.status in {"completed", "cancelled", "deferred"} for t in tasks)
            )
            if not complete and run.stop_reason == "objectives_addressed":
                run.stop_reason = "insufficient_available_evidence"
            run.provenance = {
                **run.provenance,
                "completion_assessment": {
                    "investigation_status": "satisfied" if complete else "incomplete",
                    "stop_reason": run.stop_reason,
                    "objective_gaps": gaps,
                    "deliverable_gaps": missing,
                    "decision_gaps": decision_gaps,
                    "unresolved_question_ids": [str(q.id) for q in questions],
                    "additional_automated_research_justified": bool(gaps or missing)
                    and any(t.status == "pending" for t in tasks),
                    "human_investigation_justified": bool(gaps or decision_gaps)
                    and not any(t.status == "pending" for t in tasks),
                },
            }
            if complete and pc.human_review_gates.completion:
                await self._request_review(
                    session,
                    project_id,
                    run_id,
                    "investigation-completion",
                    "Confirm evidence-backed investigation completion",
                    {"completion_gate": True},
                )
            policy = resolve_policy(self.config.documentation, project.settings)
            if "run_completed" in policy.strategic_milestones:
                await enqueue_documentation(
                    session,
                    project_id,
                    f"run:{run_id}:finished",
                    "research_milestone",
                    run_id=run_id,
                    payload={"milestone": "run_completed", "stop_reason": run.stop_reason},
                )
        if "run_completed" in pc.planning.strategic_synthesis_milestones:
            data = await project_snapshot(self.db, project_id, include_documentation=False)
            await self._strategic_synthesis(
                project_id, run_id, "run_completed", knowledge_context(data, project.description)
            )
        async with self.db.transaction() as session:
            pending_reviews = list(
                await session.scalars(
                    select(HumanReview.id).where(
                        HumanReview.run_id == run_id, HumanReview.status == "pending"
                    )
                )
            )
            run = await session.get(ResearchRun, run_id)
            assert run
            if pending_reviews:
                run.status, run.stop_reason = "review", "human_review_required"
                run.provenance = {
                    **run.provenance,
                    "completion_assessment": {
                        **run.provenance.get("completion_assessment", {}),
                        "investigation_status": "incomplete",
                        "coverage_status": "satisfied" if complete else "incomplete",
                        "stop_reason": "human_review_required",
                        "human_review_ids": [str(r) for r in pending_reviews],
                    },
                }
        if pending_reviews:
            await self._pause_clock(run_id)
            interrupt({"run_id": str(run_id), "reviews": [str(r) for r in pending_reviews]})
            await self._start_clock(run_id)
        async with self.db.transaction() as session:
            run = await session.get(ResearchRun, run_id)
            assert run
            run.ended_at = datetime.now(UTC)
        await self.reports.process_pending(project_id)
        return {"selected": [], "route": "end"}

    def graph(self, saver: AsyncPostgresSaver) -> Any:
        builder = StateGraph(State)
        for name, node in (
            ("load", self._load),
            ("schedule", self._schedule),
            ("execute", self._execute),
            ("gate", self._gate),
            ("finish", self._finish),
        ):
            builder.add_node(name, node)
        builder.add_edge(START, "load")
        builder.add_edge("load", "gate")
        for name in ("schedule", "execute", "gate"):
            builder.add_conditional_edges(
                name,
                lambda state: state["route"],
                {
                    "load": "load",
                    "schedule": "schedule",
                    "execute": "execute",
                    "gate": "gate",
                    "finish": "finish",
                },
            )
        builder.add_edge("finish", END)
        return builder.compile(checkpointer=saver)

    async def invoke(self, run_id: uuid.UUID, *, resume: bool = False) -> dict[str, Any]:
        await self.reports.assert_ready()
        await assert_runtime_ready(self.db)
        # A session advisory lock prevents two CLI processes driving the same graph thread.
        lock_id = int.from_bytes(hashlib.sha256(run_id.bytes).digest()[:8], "big", signed=True)
        async with self.db.engine.connect() as connection:
            locked = await connection.scalar(
                text("SELECT pg_try_advisory_lock(:key)"), {"key": lock_id}
            )
            await connection.commit()
            if not locked:
                raise ValueError("Run is already being driven by another process")
            try:
                async with self.db.transaction() as session:
                    run = await session.get(ResearchRun, run_id)
                    if run is None:
                        raise ValueError("Unknown research run")
                    if run.status in {"completed", "cancelled", "failed"}:
                        raise ValueError(
                            f"Run is {run.status}; terminal runs cannot resume. Inspect run diagnostics {run_id} and start a new run with the current configuration after approval."
                        )
                    if (
                        run.config_hash != self.config.fingerprint()
                        and Configuration.model_validate(run.settings) != self.config
                    ):
                        raise ValueError(
                            "Configuration changed: resume with the recorded run settings"
                        )
                    policy = ProjectResearchConfig.model_validate(
                        run.provenance.get("project_config", {})
                    )
                    if self.config.acquisition.enabled and any(
                        p.review_status != "trusted"
                        for p in (
                            policy.acquisition_permissions or self.config.acquisition.permissions
                        )
                    ):
                        raise ValueError(
                            "Approve the pending source-policy review before any live dispatch"
                        )
                    project_id = run.project_id
                    if resume:
                        pending = await session.scalar(
                            select(func.count())
                            .select_from(HumanReview)
                            .where(HumanReview.run_id == run_id, HumanReview.status == "pending")
                        )
                        if pending:
                            raise ValueError("Resolve pending reviews before resuming")
                clock = ActiveRunClock(self.db, run_id)
                self.clocks[run_id] = clock
                await clock.start()
                async with AsyncPostgresSaver.from_conn_string(
                    self.settings.checkpoint_url
                ) as saver:
                    saver.serde = JsonPlusSerializer(allowed_msgpack_modules=[])
                    graph = self.graph(saver)
                    config: Any = {
                        "configurable": {"thread_id": str(run_id)},
                        "recursion_limit": self.config.limits.max_waves * 6 + 20,
                    }
                    snapshot = await graph.aget_state(config)
                    argument: Any
                    if snapshot.values:
                        argument = Command(resume=True) if snapshot.interrupts else None
                    else:
                        argument = State(
                            project_id=str(project_id),
                            run_id=str(run_id),
                            selected=[],
                            route="schedule",
                        )
                    from langsmith import tracing_context

                    with tracing_context(enabled=self.settings.langsmith_tracing):
                        value = await graph.ainvoke(argument, config, durability="sync")
                    return cast(dict[str, Any], value)
            finally:
                try:
                    closing_clock = self.clocks.pop(run_id, None)
                    if closing_clock:
                        await closing_clock.pause()
                finally:
                    await connection.execute(
                        text("SELECT pg_advisory_unlock(:key)"), {"key": lock_id}
                    )
                    await connection.commit()
