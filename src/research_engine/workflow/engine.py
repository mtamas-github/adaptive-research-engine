"""Small-ID LangGraph state; research records and external operation receipts live in SQL."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
import uuid
from collections.abc import Awaitable, Callable
from copy import deepcopy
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

from research_engine.agents.evidence import pack_references, resolve_references
from research_engine.agents.schemas import (
    StrategicPlan,
    Synthesis,
)
from research_engine.config import Configuration, ModelProfile, Settings, config_snapshot
from research_engine.contracts import ResearchResult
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
    UsageRecord,
)
from research_engine.db.session import Database
from research_engine.pipeline.errors import ConfigError
from research_engine.pipeline.repository import Scope
from research_engine.project_config import ProjectResearchConfig
from research_engine.providers.base import AgentProvider, T
from research_engine.providers.diagnostics import (
    ApplicationContextError,
    ExecutionDeadlineError,
    OperationValidationError,
    failure_details,
)
from research_engine.providers.dispatch import observer
from research_engine.providers.openai import StructuredProvider, prompt_for, strict_schema
from research_engine.services.accounting import (
    combine,
    cumulative_model_dispatches,
    execution_components,
    interrupted_components,
    investigation_active_seconds,
    reservation_estimate,
    scoped_configuration,
    unsettled_executions,
)
from research_engine.services.acquisition_resources import (
    ResearchStageBudget,
    reserved_coverage_calls,
)
from research_engine.services.budgets import BudgetExhausted, BudgetManager
from research_engine.services.document_text import ProvenanceViolation, normalize_text, reject_nul
from research_engine.services.documentation import (
    DocumentationService,
    enqueue_documentation,
    enqueue_wave_documentation,
    resolve_policy,
)
from research_engine.services.documents import DocumentStore
from research_engine.services.operation_exposure import bound_model_request
from research_engine.services.planning_context import bounded_context, knowledge_context
from research_engine.services.reporting import project_snapshot
from research_engine.services.retrieval import SafeRetriever, extract_text
from research_engine.services.runtime import ActiveRunClock, active_elapsed, assert_runtime_ready
from research_engine.services.strategy import apply_plan
from research_engine.services.tasks import TaskRepository, transition, valid_actions
from research_engine.workflow.investigation import (
    Investigations,
    PortFactory,
    TaskOutcome,
    brief_record,
    live_ports,
    settle_investigation,
    task_brief,
)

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
        agents: AgentProvider,
    ) -> None:
        self.db, self.settings, self.config = database, settings, config
        self.agents = agents
        self.documents, self.artifacts = (
            DocumentStore(settings.storage_dir),
            DocumentStore(settings.artifact_dir),
        )
        self.reports = DocumentationService(database, settings.artifact_dir, config.documentation)
        self.investigations = Investigations(database, self.documents, self.artifacts)
        # Model, search and fetch boundaries for task investigations; tests replace it.
        self.investigation_ports: PortFactory = live_ports(config)
        self.clocks: dict[uuid.UUID, ActiveRunClock] = {}
        from research_engine.services.search import TavilySearchClient

        self.search_client = TavilySearchClient(config.search.api_key_env)
        self.acquisition_retriever: Any = None
        self.evidence_writer: Any = None
        self.report_operation_key: str | None = None
        self.retriever = SafeRetriever(
            config.research.max_download_bytes,
            config.search.retries,
            config.research.allowed_domains,
        )

    async def create_run(self, project_id: uuid.UUID, *, mode: str = "live") -> ResearchRun:
        await self.reports.assert_ready()
        await assert_runtime_ready(self.db)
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
                    {
                        "director",
                        "synthesis",
                        "verifier",
                        "critic",
                        "acquisition_planner",
                        "acquisition_extractor",
                        "acquisition_coverage",
                    }
                    | (
                        {"verifier_secondary"}
                        if "verifier_secondary" in self.config.agents
                        else set()
                    )
                )
            }
            run = ResearchRun(
                provenance={
                    "execution_protocol": "canonical-v1",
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

    async def create_continuation(
        self,
        run_id: uuid.UUID,
        *,
        passage_ids: list[uuid.UUID],
        context_passage_ids: list[uuid.UUID],
        existing_evidence_ids: list[uuid.UUID],
        allocation: Decimal,
        note: str,
        source_task_id: uuid.UUID | None = None,
        manifest_hash: str | None = None,
        allow_acquisition: bool = False,
        lead_urls: list[str] | None = None,
    ) -> ResearchTask:
        """Prepare an audited linked retry; dispatch uses the ordinary graph."""
        from research_engine.db.models import AcquisitionDocument, Source, SourcePassage
        from research_engine.services.reviews import resolve_review

        if not note.strip() or not allocation.is_finite() or allocation <= 0:
            raise ValueError("Continuation requires a reason and a positive finite allocation")
        if lead_urls and not allow_acquisition:
            raise ValueError("Discovered lead acquisition requires explicit authorization")
        if (not passage_ids and not lead_urls) or len(set(passage_ids)) != len(passage_ids):
            raise ValueError("Select distinct retained passages for continuation")
        selection = {
            "passage_ids": [str(p) for p in passage_ids],
            "context_passage_ids": [str(p) for p in dict.fromkeys(context_passage_ids)],
            "existing_evidence_ids": [str(e) for e in dict.fromkeys(existing_evidence_ids)],
            **({"lead_urls": list(dict.fromkeys(lead_urls))} if lead_urls else {}),
            "retained_only": not allow_acquisition,
        }
        proposal = {
            **selection,
            "config_hash": self.config.fingerprint(),
            "allocation": str(allocation.normalize()),
            "manifest_hash": manifest_hash,
        }
        proposal_hash = hashlib.sha256(json.dumps(proposal, sort_keys=True).encode()).hexdigest()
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
                    if run is None or run.provenance.get("execution_protocol") != "canonical-v1":
                        raise ValueError("Continuation requires an existing canonical run")
                    repo = TaskRepository(session, run.project_id)
                    await repo.project_lock()
                    if run.status not in {"review", "paused"} or run.active_started_at:
                        raise ValueError("Pause the canonical run before preparing continuation")
                    prepared = next(
                        (
                            r
                            for r in run.provenance.get("resource_revisions", [])
                            if r.get("proposal_hash") == proposal_hash
                            and (not source_task_id or r["source_task_id"] == str(source_task_id))
                        ),
                        None,
                    )
                    if prepared:
                        replacement = await repo.get(uuid.UUID(prepared["continuation_task_id"]))
                        if replacement.status != "pending" or replacement.attempt_count:
                            raise ValueError("Prepared continuation has already started")
                        review_ids = [uuid.UUID(v) for v in prepared["review_ids"]]
                    else:
                        old = Configuration.model_validate(run.settings)
                        if old.fingerprint() != run.config_hash:
                            raise ValueError("Frozen run configuration failed its integrity check")
                        before, after = config_snapshot(old), config_snapshot(self.config)
                        # Resource-only revision: preserve all policy, money, models and search limits.
                        revised = old.model_copy(deep=True)
                        for obj, proposed, names in (
                            (
                                revised.limits,
                                self.config.limits,
                                ("max_tasks", "max_waves", "max_seconds"),
                            ),
                            (revised.research, self.config.research, ("timeout",)),
                            (
                                revised.acquisition,
                                self.config.acquisition,
                                ("max_model_calls", "max_sources"),
                            ),
                        ):
                            for name in names:
                                if getattr(proposed, name) < getattr(obj, name):
                                    raise ValueError(
                                        "Continuation cannot reduce cumulative resource ceilings"
                                    )
                                setattr(obj, name, getattr(proposed, name))
                        if (
                            revised.acquisition.question_driven
                            and self.config.acquisition.question_driven
                        ):
                            for name, stage in revised.acquisition.question_driven.stages.items():
                                target = self.config.acquisition.question_driven.stages.get(name)
                                if target is None or target.max_model_calls < stage.max_model_calls:
                                    raise ValueError(
                                        "Continuation must preserve existing research stages"
                                    )
                                stage.max_model_calls = target.max_model_calls
                        revised.execution_profile = self.config.execution_profile
                        if config_snapshot(revised) != after:
                            raise ValueError(
                                "Continuation may revise cumulative calls, source/task/wave capacity and time only"
                            )
                        candidates = list(
                            await session.scalars(
                                select(ResearchTask).where(
                                    ResearchTask.project_id == run.project_id,
                                    ResearchTask.status.in_(["blocked", "failed"]),
                                )
                            )
                        )
                        candidates = [
                            t
                            for t in candidates
                            if t.provenance.get("run_id") == str(run_id)
                            and not t.provenance.get("superseded_by")
                            and (source_task_id is None or t.id == source_task_id)
                        ]
                        if len(candidates) != 1:
                            raise ValueError(
                                "Select one unresolved canonical task without a replacement"
                            )
                        source = candidates[0]
                        lineage, cursor = [], source
                        while True:
                            if (
                                cursor.id in lineage
                                or cursor.project_id != run.project_id
                                or cursor.provenance.get("run_id") != str(run_id)
                            ):
                                raise ValueError(
                                    "Continuation retry lineage must stay in the same project and run"
                                )
                            lineage.append(cursor.id)
                            if not cursor.provenance.get("retry_of"):
                                break
                            cursor = await repo.get(uuid.UUID(cursor.provenance["retry_of"]))
                        executions = list(
                            await session.scalars(
                                select(AgentExecution).where(
                                    AgentExecution.run_id == run_id,
                                    AgentExecution.task_id.in_(lineage),
                                )
                            )
                        )
                        if not any(
                            e.agent == "acquisition_snapshot" and e.status == "completed"
                            for e in executions
                        ):
                            raise ValueError(
                                "A completed canonical acquisition snapshot is required"
                            )
                        if lead_urls:
                            discovered = {
                                r["url"]
                                for e in executions
                                if e.agent == "acquisition_search" and e.status == "completed"
                                for r in (e.output or {}).get("results", [])
                            }
                            if set(lead_urls) - discovered:
                                raise ValueError(
                                    "Continuation leads must come from completed lineage search receipts"
                                )
                        for execution in executions:
                            components, unknown = await execution_components(session, execution)
                            if (
                                execution.status in {"started", "running"}
                                or unknown
                                or components.unknown_components
                            ):
                                raise ValueError(
                                    f"Resolve unsettled provider operation {execution.operation_key} first"
                                )
                        budgets = list(
                            await session.scalars(
                                select(ResearchBudget)
                                .where(
                                    ResearchBudget.project_id == run.project_id,
                                    ResearchBudget.scope_id.in_([run.project_id, run_id, *lineage]),
                                )
                                .with_for_update()
                            )
                        )
                        shared = [b for b in budgets if b.scope in {"project", "run"}]
                        if len(shared) != 2 or any(b.reserved for b in budgets):
                            raise ValueError(
                                "Continuation requires settled project, run and historical task budgets"
                            )
                        if allocation > Decimal(str(self.config.limits.task_cost)) or any(
                            allocation > b.limit - b.spent - b.reserved for b in shared
                        ):
                            raise ValueError(
                                "Continuation allocation exceeds the remaining approved budget"
                            )
                        if (
                            run.wave >= self.config.limits.max_waves
                            or float(run.active_seconds or 0) >= self.config.limits.max_seconds
                        ):
                            raise ValueError(
                                "No remaining cumulative wave or active-time allowance"
                            )
                        attempts = await session.scalar(
                            select(func.coalesce(func.sum(ResearchTask.attempt_count), 0)).where(
                                ResearchTask.project_id == run.project_id
                            )
                        )
                        if int(attempts or 0) >= self.config.limits.max_tasks:
                            raise ValueError("No remaining project execution-attempt capacity")
                        policy = ProjectResearchConfig.model_validate(
                            run.provenance.get("project_config", {})
                        )
                        acquisition = self.config.acquisition.model_copy(deep=True)
                        if policy.acquisition_permissions:
                            acquisition.permissions = policy.acquisition_permissions
                        for identifier in dict.fromkeys([*passage_ids, *context_passage_ids]):
                            passage = await session.get(SourcePassage, identifier)
                            if (
                                passage is None
                                or passage.project_id != run.project_id
                                or not passage.text
                                or hashlib.sha256(passage.text.encode()).hexdigest()
                                != passage.content_hash
                            ):
                                raise ValueError(
                                    f"Retained passage integrity or permission failure: {identifier}"
                                )
                            document = await session.get(
                                AcquisitionDocument, passage.acquisition_document_id
                            )
                            source_record = await session.get(Source, passage.source_id)
                            rule = (
                                acquisition.permission_for(
                                    source_record.canonical_url,
                                    document.provenance.get("declared_license_urls", []),
                                )
                                if document and source_record
                                else None
                            )
                            if (
                                not document
                                or document.source_id != passage.source_id
                                or document.provenance.get("policy_scope_hold")
                                or not rule
                                or rule.review_status != "trusted"
                                or not rule.access
                                or not rule.processing
                                or not (rule.passages or rule.full_document)
                            ):
                                raise ValueError(
                                    f"Retained passage is unavailable under the frozen source policy: {identifier}"
                                )
                        for identifier in existing_evidence_ids:
                            link = await session.get(Evidence, identifier)
                            claim = await session.get(Claim, link.claim_id) if link else None
                            if (
                                not link
                                or link.project_id != run.project_id
                                or link.verification_status != "verified"
                                or not claim
                                or claim.task_id not in lineage
                            ):
                                raise ValueError(
                                    f"Selected evidence is not verified in this task lineage: {identifier}"
                                )
                        reviews = list(
                            await session.scalars(
                                select(HumanReview).where(
                                    HumanReview.run_id == run_id, HumanReview.status == "pending"
                                )
                            )
                        )
                        if not reviews or any(
                            r.context.get("task_id") != str(source.id)
                            or any(
                                r.context.get(k)
                                for k in (
                                    "source_policy_review",
                                    "uncertain_operation",
                                    "uncertain_planning",
                                    "plan_id",
                                    "proposed_actions",
                                )
                            )
                            for r in reviews
                        ):
                            raise ValueError(
                                "Resolve unrelated pending approvals before retained-evidence continuation"
                            )
                        review_ids = [r.id for r in reviews]
                        replacement = await repo.retry(source.id, note, allocation)
                        replacement.provenance = {
                            **replacement.provenance,
                            "run_id": str(run_id),
                            "approved_allocation": str(allocation),
                            "research_continuation": {
                                **selection,
                                "source_run_id": str(run_id),
                                "source_task_ids": [str(v) for v in lineage],
                                "source_config_hash": run.config_hash,
                            },
                        }
                        revision = {
                            "proposal_hash": proposal_hash,
                            "source_task_id": str(source.id),
                            "continuation_task_id": str(replacement.id),
                            "review_ids": [str(v) for v in review_ids],
                            "source_config_hash": run.config_hash,
                            "source_settings": before,
                            "config_hash": self.config.fingerprint(),
                            "settings": after,
                            "allocation": str(allocation),
                            "retained_only": not allow_acquisition,
                            "reason": note,
                            "actor": "human",
                            "created_at": datetime.now(UTC).isoformat(),
                        }
                        run.provenance = {
                            **run.provenance,
                            "scope_task_ids": [str(replacement.id)],
                            "resource_revisions": [
                                *run.provenance.get("resource_revisions", []),
                                revision,
                            ],
                        }
                        run.settings, run.config_hash = after, self.config.fingerprint()
                        session.add(
                            AuditEvent(
                                project_id=run.project_id,
                                run_id=run.id,
                                actor="human",
                                event="research_continuation_prepared",
                                details=revision,
                            )
                        )
                # Use the existing approval mechanism. If interrupted between transactions,
                # repeating preparation completes this step without creating another retry.
                for review_id in review_ids:
                    async with self.db.transaction() as session:
                        review = await session.get(HumanReview, review_id)
                        pending = bool(review and review.status == "pending")
                    if pending:
                        await resolve_review(
                            self.db,
                            review_id,
                            "investigate",
                            note=note,
                            investigation_task_id=replacement.id,
                        )
                return replacement
            finally:
                await connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": lock_id})
                await connection.commit()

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
        provider_context: dict[str, Any] | None = None,
        repair_context: Callable[[T | None, dict[str, Any], int], dict[str, Any] | None]
        | None = None,
    ) -> T:
        """One durable logical operation: guards, physical attempts, repair and receipts."""
        from typing import Protocol

        from pydantic import ValidationError

        class FailureMetadata(Protocol):
            usage_metadata: dict[str, Any]
            failure_diagnostics: dict[str, Any]

        from research_engine.providers.openai import ProviderFailure
        from research_engine.providers.usage import usage_summary
        from research_engine.services.search import SearchFailure

        started = time.monotonic()
        dispatch_attempt = str(uuid.uuid4())
        is_model = isinstance(self.agents, StructuredProvider) and role in self.config.agents
        is_search = role == "acquisition_search"
        tracked = is_model or is_search
        profile = self.config.models.get(self.config.agents.get(role, "")) if is_model else None
        transport_limit = (
            profile.retries
            if profile
            else max(0, self.config.acquisition.max_search_attempts - 1)
            if is_search
            else 0
        )
        repair_limit = (
            self.config.acquisition.semantic_correction_attempts
            if is_model and provider_context is not None
            else 0
        )
        identity = request
        if role == "acquisition_coverage" and request:
            # Phase and reservation hints control dispatch, not the answer.
            identity = {
                **request,
                "context": {
                    k: v
                    for k, v in request["context"].items()
                    if k not in {"_coverage_phase", "_coverage_required_calls"}
                },
            }
            identity.pop("input_metrics", None)
        logical_hash = hashlib.sha256(
            json.dumps(identity, ensure_ascii=False, sort_keys=True, default=str).encode()
        ).hexdigest()
        # The durable operation identity describes the canonical evidence. Local labels
        # are a wire encoding only, so existing completed receipts retain their identity.
        if (
            request is not None
            and provider_context is not None
            and (
                (role == "acquisition_extractor" and "passages" in provider_context)
                or (role == "acquisition_coverage" and "support" in provider_context)
            )
        ):
            packed, bindings = pack_references(role, provider_context)
            packed["_system_prompt"] = request["system_prompt"].replace(
                "Select only supplied persistent passage/evidence/claim IDs",
                "Select only the supplied request-local reference labels",
            )
            provider_context.update(packed)
            request["reference_bindings"] = bindings
            request["system_prompt"] = packed["_system_prompt"]
            request["prompt_hash"] = hashlib.sha256(packed["_system_prompt"].encode()).hexdigest()
        attempts: list[dict[str, Any]] = []
        receipts: list[dict[str, Any]] = []
        responses: list[dict[str, str]] = []
        dispatches: set[str] = set()
        received: set[str] = set()
        metadata: dict[str, Any] = {}
        request_hash: str | None = None
        exhausted = False
        transport_used = repair_used = 0
        validation_failure: dict[str, Any] | None = None
        validation_error: Exception | None = None
        rejected_outputs: list[dict[str, str]] = []

        async with self.db.transaction() as session:
            await TaskRepository(session, project_id).project_lock()
            existing = await session.scalar(
                select(AgentExecution).where(
                    AgentExecution.run_id == run_id, AgentExecution.operation_key == key
                )
            )
            if existing and (existing.project_id != project_id or existing.task_id != task_id):
                raise ValueError("Stored operation belongs to a different project or task")
            if (
                existing
                and existing.provenance.get("logical_request_hash", logical_hash) != logical_hash
            ):
                raise ValueError(
                    f"Operation key was reused with different inputs; preserve the original operation: {key}"
                )
            if existing and existing.status == "completed":
                cached = schema.model_validate(existing.output)
                reject_nul(cached.model_dump(mode="json"))
                if validate:
                    validate(cached)
                return cached
            if existing and existing.status == "started":
                events = list(
                    await session.scalars(
                        select(AuditEvent)
                        .where(
                            AuditEvent.run_id == run_id,
                            AuditEvent.details["execution_id"].astext == str(existing.id),
                            AuditEvent.details["dispatch_attempt"].astext
                            == existing.provenance.get("dispatch_attempt"),
                        )
                        .order_by(AuditEvent.created_at, AuditEvent.id)
                    )
                )
                starts = {
                    e.details["dispatch_id"]: e.details
                    for e in events
                    if e.event == "provider_dispatch_started"
                }
                usage_events = {
                    e.details["dispatch_id"]: e.details
                    for e in events
                    if e.event == "provider_usage_received"
                }
                results = [
                    e
                    for e in events
                    if e.event in {"provider_result_validated", "provider_response_received"}
                ]
                if starts:
                    saved_ref = existing.provenance.get("request_artifact")
                    if request is not None:
                        if not saved_ref:
                            raise UncertainOperation(
                                "Dispatched operation has no retained request provenance"
                            )
                        try:
                            saved_request = json.loads(
                                self.artifacts.read(
                                    project_id, saved_ref["location"], saved_ref["content_hash"]
                                )
                            )
                        except (ValueError, OSError) as invalid:
                            raise UncertainOperation(
                                "Dispatched operation request failed integrity validation"
                            ) from invalid
                        if saved_request.get("response_schema") != request.get(
                            "response_schema"
                        ) or saved_request.get("model") != request.get("model"):
                            raise UncertainOperation("Dispatched operation schema/model changed")
                    recovered = None
                    for event in reversed(results):
                        dispatch_id = event.details["dispatch_id"]
                        receipt = usage_events.get(dispatch_id, {}).get("receipt", {})
                        if dispatch_id not in starts or not (
                            receipt.get("usage_available") or receipt.get("credits") is not None
                        ):
                            continue
                        if profile and (
                            starts[dispatch_id].get("provider") != profile.provider
                            or starts[dispatch_id].get("model") != profile.model
                        ):
                            continue
                        artifact = event.details.get("response_artifact")
                        if not artifact:
                            continue
                        try:
                            raw = self.artifacts.read(
                                project_id, artifact["location"], artifact["content_hash"]
                            )
                            candidate = schema.model_validate_json(raw)
                            if request is not None:
                                physical_hash = starts[dispatch_id].get("request_hash")
                                if physical_hash and (
                                    not saved_ref or physical_hash != saved_ref["content_hash"]
                                ):
                                    continue
                                if "reference_bindings" in saved_request and (
                                    not physical_hash
                                    or resolve_references(
                                        candidate, saved_request["reference_bindings"]
                                    )
                                ):
                                    continue
                            reject_nul(candidate.model_dump(mode="json"))
                            if validate:
                                validate(candidate)
                        except (ValidationError, ValueError, OSError):
                            continue
                        recovered = candidate
                        break
                    if recovered is None:
                        raise UncertainOperation(
                            f"Dispatched operation lacks a compatible validated receipt/result: {key}"
                        )
                    existing.status, existing.output, existing.error = (
                        "completed",
                        recovered.model_dump(mode="json"),
                        None,
                    )
                    known = [
                        e.details["receipt"]
                        for e in events
                        if e.event == "provider_usage_received" and e.details.get("kind") == "model"
                    ]
                    existing.provenance = {
                        **existing.provenance,
                        **usage_summary(known),
                        "receipt_recovered": True,
                        "usage_complete": set(starts) <= set(usage_events),
                    }
                    session.add(
                        AuditEvent(
                            project_id=project_id,
                            run_id=run_id,
                            task_id=task_id,
                            actor=role,
                            event="operation_receipt_recovered",
                            details={
                                "execution_id": str(existing.id),
                                "operation_key": key,
                                "paid_calls": 0,
                            },
                        )
                    )
                    return recovered
                session.add(
                    AuditEvent(
                        project_id=project_id,
                        run_id=run_id,
                        task_id=task_id,
                        actor=role,
                        event="operation_restart_without_dispatch",
                        details={"execution_id": str(existing.id), "operation_key": key},
                    )
                )
            if existing:
                validation_failure = deepcopy(existing.provenance.get("validation_failure"))
                rejected_outputs = list(existing.provenance.get("rejected_outputs", []))
                policy = existing.provenance.get("retry_policy", {})
                transport_used, repair_used = (
                    int(policy.get("transport_used", 0)),
                    int(policy.get("repair_used", 0)),
                )
                if policy.get("exhausted"):
                    if validation_failure:
                        raise OperationValidationError(
                            validation_failure["message"],
                            existing.provenance,
                            validation_failure.get("output_artifact") or {},
                            stage=key,
                            validation=validation_failure.get("validation"),
                        )
                    error = ProviderFailure(
                        role,
                        [],
                        existing.provenance.get("usage_receipts", []),
                        attempts=existing.provenance.get("attempts", []),
                        request=existing.provenance.get("request", {}),
                    )
                    error.failure_diagnostics = existing.provenance.get(
                        "failure", error.failure_diagnostics
                    )
                    raise error
                existing.retry_count += 1
                existing.status, existing.error = "started", None
                execution = existing
            else:
                execution = AgentExecution(
                    project_id=project_id,
                    run_id=run_id,
                    task_id=task_id,
                    operation_key=key,
                    agent=role,
                    status="started",
                )
                session.add(execution)
                await session.flush()
            execution_id = execution.id
            execution.provenance = {
                **execution.provenance,
                "logical_request_hash": logical_hash,
                **({"dispatch_attempt": dispatch_attempt} if tracked else {}),
            }
            if profile:
                execution.provider, execution.model = profile.provider, profile.model

        async def save_request() -> None:
            nonlocal request_hash
            if request is None:
                return
            if provider_context is not None:
                request["context"] = {
                    k: v
                    for k, v in provider_context.items()
                    if k not in {"_system_prompt", "_remaining_seconds"}
                }
                payload = json.dumps(request["context"], ensure_ascii=False)
                request["input_metrics"] = {
                    **request.get("input_metrics", {}),
                    "body_chars": len(payload),
                    "body_utf8_bytes": len(payload.encode()),
                }
            request_hash, location = self.artifacts.put(
                project_id, json.dumps(request, ensure_ascii=False, default=str).encode()
            )
            async with self.db.transaction() as session:
                execution = cast(AgentExecution, await session.get(AgentExecution, execution_id))
                execution.provenance = {
                    **execution.provenance,
                    "request_artifact": {"location": location, "content_hash": request_hash},
                    "original_request_artifact": execution.provenance.get(
                        "original_request_artifact",
                        {"location": location, "content_hash": request_hash},
                    ),
                    "input_metrics": request.get("input_metrics", {}),
                }
                session.add(
                    AuditEvent(
                        project_id=project_id,
                        run_id=run_id,
                        task_id=task_id,
                        actor=role,
                        event="operation_request_prepared",
                        details={
                            "execution_id": str(execution_id),
                            "dispatch_attempt": dispatch_attempt,
                            "request_artifact": execution.provenance["request_artifact"],
                        },
                    )
                )
                await session.execute(
                    insert(Artifact)
                    .values(
                        project_id=project_id,
                        run_id=run_id,
                        task_id=task_id,
                        kind="agent_request",
                        content_hash=request_hash,
                        location=location,
                    )
                    .on_conflict_do_nothing(index_elements=["project_id", "kind", "content_hash"])
                )

        async def persist_dispatch(event: str, detail: dict[str, Any]) -> None:
            details = dict(detail)
            if event == "provider_dispatch_started":
                details["request_hash"] = request_hash
                await self._operation_preflight(
                    project_id, run_id, task_id, role, schema, request=request
                )
                if profile and request:
                    bound = bound_model_request(
                        request,
                        profile,
                        contingency_fraction=self.config.accounting.interrupted_contingency_fraction,
                        request_artifact_content_hash=request_hash,
                    )
                    if bound:
                        details["exposure_bound"] = bound
            if "response_text" in details:
                digest, location = self.artifacts.put(
                    project_id, details.pop("response_text").encode()
                )
                details["response_artifact"] = {"content_hash": digest, "location": location}
            async with self.db.transaction() as session:
                policy = self.config.acquisition.question_driven
                if event == "provider_dispatch_started" and policy and policy.enabled and task_id:
                    resources = ResearchStageBudget(policy)
                    stage = resources.stage_for(role, key, (request or {}).get("context")) or {
                        "acquisition_search": "acquisition",
                        "acquisition_extractor": "extraction",
                        "verifier": "verification",
                        "acquisition_coverage": "coverage",
                        "acquisition_writer": "report",
                        "critic": "criticism",
                    }.get(role)
                    if stage:
                        await TaskRepository(session, project_id).project_lock()
                        task = cast(ResearchTask, await session.get(ResearchTask, task_id))
                        measured = [
                            await execution_components(session, e, unsettled_only=True)
                            for e in await unsettled_executions(session, run_id, task_id)
                        ]
                        if any(unknown for _, unknown in measured):
                            raise BudgetExhausted(
                                "Unbounded provider exposure blocks research-stage dispatch"
                            )
                        current_run = cast(ResearchRun, await session.get(ResearchRun, run_id))
                        report_allocation = self._report_allocation(
                            current_run, task_id, role, (request or {}).get("context", {})
                        )
                        available = (
                            report_allocation
                            if report_allocation is not None
                            else Decimal(
                                str(task.provenance.get("reservation", task.estimated_cost))
                            )
                        ) - combine([c for c, _ in measured]).exposure
                        if profile and request:
                            details["research_resources"] = await resources.before_model(
                                session,
                                project_id=project_id,
                                run_id=run_id,
                                task_id=task_id,
                                stage=stage,
                                role=role,
                                key=key,
                                request=request,
                                profile=profile,
                                available_usd=available,
                            )
                        else:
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
            if event == "provider_dispatch_started":
                dispatches.add(details["dispatch_id"])
            elif event == "provider_usage_received":
                received.add(details["dispatch_id"])
                if details.get("kind") == "model":
                    receipts.append(details["receipt"])
            elif details.get("response_artifact"):
                responses.append(details["response_artifact"])

        def aggregate(current: dict[str, Any]) -> dict[str, Any]:
            result = {
                **current,
                "attempts": attempts,
                "duration_seconds": time.monotonic() - started,
                "retry_count": 0,
                "retry_policy": {
                    "transport_used": transport_used,
                    "repair_used": repair_used,
                    "exhausted": exhausted,
                },
            }
            if responses:
                result["response_artifacts"] = list(responses)
            if validation_failure:
                result["validation_failure"] = validation_failure
            if rejected_outputs:
                result["rejected_outputs"] = list(rejected_outputs)
            if is_model:
                result.update(
                    usage_summary(receipts if tracked else current.get("usage_receipts", []))
                )
                result["usage_complete"] = dispatches <= received
                if dispatches:
                    result.pop("accounting_components", None)
            elif tracked:
                result["usage_complete"] = dispatches <= received
            return result

        token = observer.set(persist_dispatch)
        try:
            while True:
                attempt_started = time.monotonic()
                await save_request()
                rejected_value: T | None = None
                try:
                    await self._operation_preflight(
                        project_id, run_id, task_id, role, schema, request=request
                    )
                    async with self.db.transaction() as session:
                        run = await session.get(ResearchRun, run_id)
                        assert run is not None
                        remaining = self.config.limits.max_seconds - await self._active_elapsed(run)
                        if task_id is not None:
                            used = await investigation_active_seconds(session, run_id, task_id)
                            remaining = min(
                                remaining,
                                self.config.research.timeout - used - (time.monotonic() - started),
                            )
                    writer = self._protected_writer(role) if task_id is not None else None
                    if writer:
                        remaining -= writer.timeout
                        if remaining <= 0 or (profile and remaining < profile.timeout):
                            raise ExecutionDeadlineError(
                                "Research stopped to preserve factual writer time"
                            )
                    coverage_context = (request or {}).get("context", {})
                    required = reserved_coverage_calls(coverage_context)
                    final_reserve = 0.0
                    if required:
                        coverage_profile = self.config.models[
                            self.config.acquisition.coverage_profile
                        ]
                        final_reserve = required * coverage_profile.timeout
                    if final_reserve and profile and remaining < profile.timeout + final_reserve:
                        raise ExecutionDeadlineError(
                            "Research stopped to preserve post-verification coverage time"
                        )
                    if remaining <= 0 or (profile is not None and remaining < profile.timeout):
                        raise ExecutionDeadlineError("Active execution allowance exhausted")
                    if provider_context is not None:
                        provider_context["_remaining_seconds"] = remaining
                    deadline = asyncio.timeout(remaining)
                    try:
                        async with deadline:
                            result, current = await call()
                    except TimeoutError as timeout:
                        if deadline.expired():
                            raise ExecutionDeadlineError(
                                "Active operation time allowance exhausted"
                            ) from timeout
                        raise
                    metadata = aggregate(current)
                    attempts.extend(
                        {**a, "attempt": len(attempts) + index + 1}
                        for index, a in enumerate(current.get("attempts", []))
                    )
                    result = schema.model_validate(result.model_dump())
                    rejected_value = result
                    unknown_refs = (
                        resolve_references(result, request["reference_bindings"])
                        if request is not None and "reference_bindings" in request
                        else []
                    )
                    try:
                        reject_nul(result.model_dump(mode="json"))
                        if validate:
                            validate(result)
                        if unknown_refs:
                            raise ValueError(f"Unknown request-local references: {unknown_refs}")
                    except ProvenanceViolation:
                        raise
                    except ValueError as invalid:
                        digest, location = self.artifacts.put(
                            project_id, result.model_dump_json().encode()
                        )
                        raise OperationValidationError(
                            str(invalid),
                            metadata,
                            {"content_hash": digest, "location": location},
                            stage=key,
                            validation=getattr(invalid, "validation_details", None),
                        ) from invalid
                    metadata = aggregate(current)
                    break
                except (BudgetExhausted, ExecutionDeadlineError, ProvenanceViolation):
                    raise
                except Exception as error:
                    current = getattr(error, "usage_metadata", {})
                    if not isinstance(error, OperationValidationError):
                        attempts.extend(
                            {**a, "attempt": len(attempts) + index + 1}
                            for index, a in enumerate(current.get("attempts", []))
                        )
                    detail = getattr(error, "failure_diagnostics", None) or failure_details(error)
                    last = attempts[-1] if attempts else {}
                    category = detail.get("category") or last.get("category")
                    repair = isinstance(
                        error, (OperationValidationError, ValidationError)
                    ) or category in {
                        "structured_output_validation",
                        "source_reference_validation",
                        "search_plan_validation",
                        "incomplete_response",
                    }
                    transient = (
                        (isinstance(error, SearchFailure) and error.retryable)
                        or (
                            isinstance(error, ProviderFailure)
                            and last.get("category") in {"connection", "timeout"}
                        )
                        or (
                            isinstance(error, ProviderFailure)
                            and last.get("category") == "http_error"
                            and last.get("http_status", 0) in {408, 429, 500, 502, 503, 504}
                        )
                    )
                    can_repair = (
                        repair and provider_context is not None and repair_used < repair_limit
                    )
                    can_retry = transient and transport_used < transport_limit
                    rejected = getattr(error, "output_artifact", None) or (
                        responses[-1] if repair and responses else None
                    )
                    if repair and validation_failure is None:
                        validation_failure = deepcopy(detail)
                        validation_error = error
                        if rejected:
                            validation_failure.setdefault("output_artifact", rejected)
                    if rejected and rejected not in rejected_outputs:
                        rejected_outputs.append(rejected)
                    if repair and attempts:
                        attempts[-1]["validation_status"] = "rejected"
                    if rejected:
                        async with self.db.transaction() as session:
                            await session.execute(
                                insert(Artifact)
                                .values(
                                    project_id=project_id,
                                    run_id=run_id,
                                    task_id=task_id,
                                    kind="acquisition_rejected_output",
                                    **rejected,
                                    provenance={"authoritative_evidence": False},
                                )
                                .on_conflict_do_nothing(
                                    index_elements=["project_id", "kind", "content_hash"]
                                )
                            )
                    if can_repair:
                        assert provider_context is not None
                        repair_used += 1
                        if repair_context is not None:
                            targeted = repair_context(rejected_value, detail, repair_used)
                            if targeted is not None:
                                if request is not None and "reference_bindings" in request:
                                    targeted, request["reference_bindings"] = pack_references(
                                        role, targeted
                                    )
                                runtime = {
                                    name: provider_context[name]
                                    for name in (
                                        "_system_prompt",
                                        "_remaining_seconds",
                                        "_semantic_repair_managed",
                                        "_research_stage",
                                    )
                                    if name in provider_context
                                }
                                provider_context.clear()
                                provider_context.update(targeted)
                                provider_context.update(runtime)
                        feedback = detail.get("validation")
                        if feedback and feedback.get("field") == "supporting_evidence_ids":
                            # Full rejected values and admission set stay in the receipt.
                            # Repeat only the bad references in the provider repair.
                            ids = feedback["actual"]
                            permitted = set(feedback["expected"])
                            feedback = {
                                "field": feedback["field"],
                                "invalid_or_repeated": [
                                    v
                                    for i, v in enumerate(ids)
                                    if v not in permitted or v in ids[:i]
                                ],
                                "expected": "Distinct supporting IDs from support[].evidence[].id",
                            }
                        if feedback and request and "reference_bindings" in request:
                            local = {v: k for k, v in request["reference_bindings"].items()}

                            def wire_feedback(v: Any, local: dict[str, str] = local) -> Any:
                                if isinstance(v, list):
                                    return [wire_feedback(item) for item in v]
                                if isinstance(v, dict):
                                    return {k: wire_feedback(item) for k, item in v.items()}
                                return (
                                    local.get(v, v.removeprefix("unbound:"))
                                    if isinstance(v, str)
                                    else v
                                )

                            feedback = wire_feedback(feedback)
                        provider_context["correction"] = {
                            "attempt": repair_used,
                            "validation": feedback,
                            # Structured field feedback already identifies the
                            # error. Repeating its full expected-ID lists in the
                            # message caused the recorded M3 packing failure.
                            "reason": (
                                "Correct the fields identified by validation feedback"
                                if detail.get("validation")
                                else str(error)[:2000]
                            ),
                            "instruction": "Correct the rejected fields using the same supplied evidence and schema. Do not relax permissions or evidence standards.",
                        }
                        if profile is not None:

                            def packed_chars() -> int:
                                return len(
                                    json.dumps(
                                        {
                                            k: v
                                            for k, v in provider_context.items()
                                            if k
                                            not in {
                                                "_system_prompt",
                                                "_remaining_seconds",
                                                "_semantic_repair_managed",
                                                "_research_stage",
                                            }
                                        },
                                        ensure_ascii=False,
                                    )
                                )

                            if feedback and feedback.get("field") == "supporting_evidence_ids":
                                # Preserve original text, eligible support and methodology.
                                # Only optional navigation/echoed errors may yield to feedback.
                                for optional in (
                                    "provisional_index",
                                    "prior_gap_leads",
                                    "acquired_documents",
                                ):
                                    if packed_chars() <= profile.max_context_chars:
                                        break
                                    provider_context.pop(optional, None)
                                if packed_chars() > profile.max_context_chars:
                                    feedback.pop("invalid_or_repeated", None)
                            # Only context-only neighbours are optional. An
                            # explicitly referenceable adjacent original remains
                            # part of the essential evidence supplied for repair.
                            adjacent = provider_context.get("adjacent_passages")
                            referenceable = set(
                                provider_context.get("referenceable_adjacent_passage_ids", [])
                            )
                            optional_adjacent = (
                                [key for key in reversed(adjacent) if key not in referenceable]
                                if isinstance(adjacent, dict)
                                else []
                            )
                            prior_omitted = provider_context.get(
                                "adjacent_context_unavailable", {}
                            ).get("passage_count", 0)
                            removed = 0
                            while (
                                packed_chars() > profile.max_context_chars
                                and isinstance(adjacent, dict)
                                and optional_adjacent
                            ):
                                adjacent.pop(optional_adjacent.pop(0))
                                removed += 1
                                provider_context["adjacent_context_unavailable"] = {
                                    "passage_count": prior_omitted + removed,
                                    "reason": "Optional adjacent context omitted to fit correction feedback; originals remain retained. Do not infer missing qualifications from absent context.",
                                }
                            if packed_chars() > profile.max_context_chars:
                                exhausted = True
                                await save_request()
                                raise ApplicationContextError(
                                    "Semantic correction cannot fit the configured context; retained valid items remain recoverable",
                                    packed_chars(),
                                    profile.max_context_chars,
                                ) from error
                    elif can_retry:
                        transport_used += 1
                    exhausted = (repair or transient) and not (can_repair or can_retry)
                    metadata = aggregate(current)
                    async with self.db.transaction() as session:
                        execution = cast(
                            AgentExecution, await session.get(AgentExecution, execution_id)
                        )
                        execution.provenance = {**execution.provenance, **metadata}
                        session.add(
                            AuditEvent(
                                project_id=project_id,
                                run_id=run_id,
                                task_id=task_id,
                                actor=role,
                                event="agent_attempt_failed",
                                details={
                                    "execution_id": str(execution_id),
                                    "operation_key": key,
                                    "failure": detail,
                                    "rejected_output": rejected,
                                    "duration_seconds": time.monotonic() - attempt_started,
                                    "will_retry": can_repair or can_retry,
                                },
                            )
                        )
                    if not (can_repair or can_retry):
                        cast(FailureMetadata, error).usage_metadata = metadata
                        raise
                    if can_retry and not can_repair:
                        await asyncio.sleep(min(2 ** (transport_used - 1), 8))
        except Exception as error:
            detail = getattr(error, "failure_diagnostics", None) or failure_details(error)
            if validation_failure and isinstance(
                error, (BudgetExhausted, ExecutionDeadlineError, ApplicationContextError)
            ):
                # The guard prevents another paid correction; it does not erase
                # the model output's original rejection or change the guard type.
                blocker = deepcopy(detail)
                detail = {
                    **validation_failure,
                    "repair_blocker": blocker,
                    "terminal_error_type": type(error).__name__,
                    "exception_chain": [
                        type(validation_error).__name__
                        if validation_error is not None
                        else validation_failure.get("error_type", "OperationValidationError"),
                        *(
                            [type(validation_error.__cause__).__name__]
                            if validation_error is not None and validation_error.__cause__
                            else []
                        ),
                        *blocker.get("exception_chain", [type(error).__name__]),
                    ],
                }
                error.args = (
                    f"{validation_failure.get('message', 'Model output validation failed')}; "
                    f"correction blocked: {blocker.get('message', type(error).__name__)}",
                )
                error.__cause__ = validation_error
            detail = {
                **detail,
                "stage": key,
                "dispatched": bool(dispatches)
                if tracked
                else bool(getattr(error, "usage_metadata", {}).get("attempts")),
                "attempts": attempts,
            }
            current = getattr(error, "usage_metadata", {})
            metadata = aggregate(current)
            if tracked and not dispatches:
                metadata.update(actual_cost=0, usage_complete=True, accounting_components={})
            cast(FailureMetadata, error).failure_diagnostics = detail
            cast(FailureMetadata, error).usage_metadata = metadata
            async with self.db.transaction() as session:
                execution = cast(AgentExecution, await session.get(AgentExecution, execution_id))
                execution.status, execution.error = "failed", type(error).__name__
                execution.duration_seconds = time.monotonic() - started
                execution.provenance = {**execution.provenance, **metadata, "failure": detail}
                session.add(
                    AuditEvent(
                        project_id=project_id,
                        run_id=run_id,
                        task_id=task_id,
                        actor=role,
                        event="agent_operation_failed",
                        details={
                            "execution_id": str(execution_id),
                            "operation_key": key,
                            "failure": detail,
                            "duration_seconds": execution.duration_seconds,
                        },
                    )
                )
                session.add(
                    AuditEvent(
                        project_id=project_id,
                        run_id=run_id,
                        task_id=task_id,
                        actor=role,
                        event="agent_failed_usage",
                        details={"execution_id": str(execution_id), "usage": metadata},
                    )
                )
            raise
        finally:
            observer.reset(token)
        async with self.db.transaction() as session:
            execution = cast(AgentExecution, await session.get(AgentExecution, execution_id))
            execution.status, execution.output, execution.error = (
                "completed",
                result.model_dump(mode="json"),
                None,
            )
            execution.duration_seconds = time.monotonic() - started
            for field in ("provider", "model", "prompt_hash"):
                if field in metadata:
                    setattr(execution, field, metadata[field])
            execution.provenance = {**execution.provenance, **metadata}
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

    async def synthesize_only(
        self,
        run_id: uuid.UUID,
        task_id: uuid.UUID,
        *,
        writer_profile: str,
        allocation: Decimal,
        max_output_tokens: int = 8192,
        max_context_chars: int | None = None,
        report_cost_limit: Decimal | None = None,
        allow_paid: bool = False,
        proposal_hash: str | None = None,
    ) -> dict[str, Any]:
        """Prepare or execute one separately funded factual report, never research."""
        from research_engine.agents.acquisition import InvestigationInput
        from research_engine.agents.answers import ResearchNarrative
        from research_engine.services import answers
        from research_engine.services.acquisition import EvidenceAcquisition

        if not allocation.is_finite() or allocation <= 0 or max_output_tokens < 1:
            raise ValueError("Synthesis requires a positive finite allocation and output allowance")
        if writer_profile not in self.config.models:
            raise ValueError("Unknown factual writer model profile")
        original_config, original_provider = self.config, self.agents
        async with self.db.transaction() as session:
            run = await session.get(ResearchRun, run_id)
            task = await session.get(ResearchTask, task_id)
            if (
                run is None
                or task is None
                or task.project_id != run.project_id
                or task.provenance.get("run_id") != str(run_id)
                or run.provenance.get("execution_protocol") != "canonical-v1"
                or not self.config.workflow.research_only
                or run.status == "cancelled"
                or run.active_started_at
                or task.status not in {"completed", "blocked"}
                or not task.provenance.get("knowledge_committed")
            ):
                raise ValueError("Synthesis-only requires settled canonical research at rest")
            if (
                Configuration.model_validate(run.settings).fingerprint()
                != self.config.fingerprint()
            ):
                raise ValueError("Prepare synthesis from the unchanged frozen run configuration")
            outstanding = await unsettled_executions(session, run_id, task_id)
            existing_reports = run.provenance.get("report_operations", {})
            if any(
                row.agent != "acquisition_writer"
                or not any(
                    report.get("status") == "reserved"
                    and report.get("task_id") == str(task_id)
                    and row.operation_key.startswith(
                        f"{task_id}:acquisition:qd:report:{report.get('corpus_fingerprint')}:"
                    )
                    for report in existing_reports.values()
                )
                for row in outstanding
            ):
                raise BudgetExhausted("Settle outstanding research operations before synthesis")
            epoch = task.provenance.get("investigation_epoch")
            snapshot_key = f"{task_id}:acquisition:inputs"
            if epoch:
                snapshot_key = f"epoch:{epoch}:" + snapshot_key
            snapshot = await session.scalar(
                select(AgentExecution).where(
                    AgentExecution.run_id == run_id,
                    AgentExecution.task_id == task_id,
                    AgentExecution.operation_key == snapshot_key,
                    AgentExecution.status == "completed",
                )
            )
            if snapshot is None:
                raise ValueError("Synthesis-only requires validated frozen acquisition inputs")
            coverage = task.provenance.get("acquisition_coverage")
            if not isinstance(coverage, dict):
                raise ValueError("Persisted research coverage is unavailable")
            project_id = run.project_id
            source_config_hash = run.config_hash
            frozen = InvestigationInput.model_validate(snapshot.output)
        c = EvidenceAcquisition(self, project_id, run_id, task_id)
        c.epoch = epoch
        c.apply_inputs(frozen)
        await c.restore()
        report_config = self.config.model_copy(deep=True)
        profile = report_config.models[writer_profile].model_copy(deep=True)
        configured_output_limit = profile.max_output_tokens
        # This is an explicit report-only model/output override, not a revision of
        # the frozen investigation or its already settled operations.
        profile.max_output_tokens = max_output_tokens
        profile.retries = 0
        profile.fallbacks = []
        if not profile.structured_output or profile.purpose != "chat":
            raise ValueError("Factual synthesis requires a structured chat model")
        import yaml

        catalogue = yaml.safe_load((self.settings.config_dir / "models.yaml").read_text()) or {}
        reviewed = ModelProfile.model_validate(catalogue.get(writer_profile, profile.model_dump()))
        if (reviewed.provider, reviewed.model) != (profile.provider, profile.model):
            raise ValueError("Configured writer differs from the reviewed model profile")
        if max_output_tokens > max(configured_output_limit, reviewed.max_output_tokens):
            raise ValueError("Synthesis output allowance exceeds the configured model support")
        context_limit = max_context_chars or reviewed.max_context_chars
        if (
            context_limit > max(profile.max_context_chars, reviewed.max_context_chars)
            or context_limit < 1000
        ):
            raise ValueError("Synthesis context allowance exceeds the configured model support")
        profile.max_context_chars = context_limit
        report_config.models[writer_profile] = profile
        report_config.agents["acquisition_writer"] = writer_profile
        report_config.acquisition.writer_profile = writer_profile
        policy = report_config.acquisition.question_driven
        if policy is None or not policy.enabled or "report" not in policy.stages:
            raise ValueError("Factual synthesis requires configured report-stage controls")
        original_report_limit = Decimal(str(policy.stages["report"].max_cost_usd))
        if report_cost_limit is not None:
            if not report_cost_limit.is_finite() or report_cost_limit <= 0:
                raise ValueError("Report-stage allocation must be positive and finite")
            if report_cost_limit > Decimal(str(report_config.limits.max_cost)):
                raise ValueError("Report-stage allocation exceeds the unchanged financial ceiling")
            policy.stages["report"].max_cost_usd = report_cost_limit
        c.config.writer_profile = writer_profile
        self.config = report_config
        try:
            prepared = await answers.prepare_synthesis(c, coverage, profile=profile)
            fingerprint = prepared["fingerprint"]
            operation_key = (
                f"factual-report:{task_id}:{fingerprint}:{writer_profile}:{max_output_tokens}"
            )
            self.report_operation_key = operation_key
            c.report_operation_key = operation_key
            requests = []
            for context in prepared["contexts"]:
                request, _ = await self.agent_request(
                    run_id, "acquisition_writer", ResearchNarrative, context, lossless=True
                )
                requests.append(request)
            worst_case = sum(
                (ResearchStageBudget.model_ceiling(request, profile) for request in requests),
                Decimal(0),
            )
            policy = self.config.acquisition.question_driven
            if policy is None or not policy.enabled or "report" not in policy.stages:
                raise ValueError("Factual synthesis requires configured report-stage controls")
            async with self.db.transaction() as session:
                run = cast(ResearchRun, await session.get(ResearchRun, run_id))
                stage = await ResearchStageBudget(policy).snapshot(
                    session, project_id=project_id, run_id=run_id, task_id=task_id
                )
                used = await cumulative_model_dispatches(session, run_id, task_id)
                active_used = await investigation_active_seconds(session, run_id, task_id)
                budgets = list(
                    await session.scalars(
                        select(ResearchBudget).where(
                            ResearchBudget.project_id == project_id,
                            ResearchBudget.scope_id.in_([project_id, run_id, task_id]),
                        )
                    )
                )
                if {b.scope for b in budgets} != {"project", "run", "task"}:
                    raise ValueError("Synthesis requires existing project, run and task budgets")
                available = min(b.limit - b.spent - b.reserved for b in budgets)
                report_state = run.provenance.get("report_operations", {}).get(operation_key, {})
                own_reserved = report_state.get("status") == "reserved"
                reused = set(
                    await session.scalars(
                        select(AgentExecution.operation_key).where(
                            AgentExecution.run_id == run_id,
                            AgentExecution.task_id == task_id,
                            AgentExecution.status == "completed",
                            AgentExecution.operation_key.startswith(
                                f"{task_id}:acquisition:qd:report:{fingerprint}:"
                            ),
                        )
                    )
                )
                remaining_calls = sum(
                    f"{task_id}:acquisition:qd:report:{fingerprint}:{index}" not in reused
                    for index in range(len(requests))
                )
                consumed = Decimal(0)
                if own_reserved:
                    available += allocation
                    costs = [
                        await execution_components(session, row, unsettled_only=True)
                        for row in outstanding
                    ]
                    if any(unknown for _, unknown in costs):
                        raise BudgetExhausted("Reconcile uncertain report usage before retrying")
                    consumed = combine([cost for cost, _ in costs]).exposure
                report_limit = policy.stages["report"]
                blockers = []
                if allocation > available:
                    blockers.append("Requested report reservation exceeds available approved funds")
                if allocation + stage["stages"]["report"]["cost"] - consumed > Decimal(
                    str(report_limit.max_cost_usd)
                ):
                    blockers.append(
                        "Report allocation exceeds the unchanged report-stage monetary ceiling"
                    )
                if worst_case > allocation:
                    blockers.append("Packed requests exceed the proposed report allocation")
                if (
                    stage["stages"]["report"]["model_calls"] + remaining_calls
                    > report_limit.max_model_calls
                ):
                    blockers.append("Report-stage call allowance cannot cover all packed sections")
                if used + remaining_calls > self.config.acquisition.max_model_calls:
                    blockers.append("Cumulative model-call allowance cannot cover the report")
                if active_used + remaining_calls * profile.timeout > self.config.research.timeout:
                    blockers.append("Investigation active-time allowance cannot cover the report")
                if (
                    await self._active_elapsed(run) + remaining_calls * profile.timeout
                    > self.config.limits.max_seconds
                ):
                    blockers.append("Run active-time allowance cannot cover the report")
            proposal = {
                "version": 1,
                "kind": "factual_synthesis_only",
                "run_id": str(run_id),
                "task_id": str(task_id),
                "source_config_hash": source_config_hash,
                "corpus_fingerprint": fingerprint,
                "operation_key": operation_key,
                "writer_profile": writer_profile,
                "model_profile": profile.model_dump(mode="json"),
                "allocation": str(allocation),
                "context_chars": [
                    len(json.dumps(request["context"], ensure_ascii=False)) for request in requests
                ],
                "context_utf8_bytes": [
                    len(json.dumps(request["context"], ensure_ascii=False).encode())
                    for request in requests
                ],
                "conservative_cost_usd": str(worst_case),
                "required_model_calls": len(requests),
                "financial_limit_usd": str(self.config.limits.max_cost),
                "report_stage_limit_usd": str(report_limit.max_cost_usd),
                "previous_report_stage_limit_usd": str(original_report_limit),
                "report_stage_model_call_limit": report_limit.max_model_calls,
                "inventory": prepared.get("inventory", []),
                "requests": requests,
            }
            identity = hashlib.sha256(
                json.dumps(proposal, sort_keys=True, ensure_ascii=False).encode()
            ).hexdigest()
            manifest = {
                **proposal,
                "proposal_hash": identity,
                "blockers": blockers,
                "paid_calls": 0,
            }
            if not allow_paid:
                return manifest
            if proposal_hash != identity:
                raise ValueError(
                    "Explicit synthesis approval requires the exact current proposal hash"
                )
            if report_state.get("status") == "settled":
                if reference := report_state.get("result_artifact"):
                    self.artifacts.read(
                        project_id, reference["location"], reference["content_hash"]
                    )
                return {
                    **manifest,
                    "already_settled": True,
                    "result_artifact": report_state.get("result_artifact"),
                }
            if blockers:
                raise BudgetExhausted("; ".join(blockers))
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
                        await TaskRepository(session, project_id).project_lock()
                        run = cast(ResearchRun, await session.get(ResearchRun, run_id))
                        task = cast(ResearchTask, await session.get(ResearchTask, task_id))
                        if (
                            run.config_hash != source_config_hash
                            or run.active_started_at
                            or task.status not in {"completed", "blocked"}
                            or not task.provenance.get("knowledge_committed")
                            or task.provenance.get("acquisition_coverage") != coverage
                        ):
                            raise ValueError("Research state changed after synthesis preparation")
                        fresh = await answers.prepare_synthesis(c, coverage, profile=profile)
                        if fresh["fingerprint"] != fingerprint:
                            raise ValueError(
                                "Research evidence changed after synthesis preparation"
                            )
                        before = dict(run.provenance.get("report_operations", {}))
                        prior = before.get(operation_key)
                        if prior and (
                            prior.get("status") != "reserved"
                            or prior.get("proposal_hash") != identity
                            or Decimal(prior["allocation"]) != allocation
                        ):
                            raise ValueError(
                                "A report operation already owns this request; inspect its receipts before retrying"
                            )
                        existing_ids = (
                            {uuid.UUID(key) for key in prior["prior_execution_ids"]}
                            if prior
                            else set(
                                await session.scalars(
                                    select(AgentExecution.id).where(
                                        AgentExecution.run_id == run_id,
                                        AgentExecution.task_id == task_id,
                                    )
                                )
                            )
                        )
                        if not prior:
                            await BudgetManager(session, project_id).reserve(
                                run_id, task_id, allocation
                            )
                        before[operation_key] = {
                            "task_id": str(task_id),
                            "allocation": str(allocation),
                            "status": "reserved",
                            "proposal_hash": identity,
                            "model_profile": profile.model_dump(mode="json"),
                            "source_config_hash": source_config_hash,
                            "corpus_fingerprint": fingerprint,
                            "prior_execution_ids": sorted(str(key) for key in existing_ids),
                            "report_stage_limit_usd": str(report_limit.max_cost_usd),
                        }
                        run.provenance = {**run.provenance, "report_operations": before}
                        if not prior:
                            session.add(
                                AuditEvent(
                                    project_id=project_id,
                                    run_id=run_id,
                                    task_id=task_id,
                                    actor="human",
                                    event="factual_report_authorized",
                                    details=before[operation_key],
                                )
                            )
                    if isinstance(self.agents, StructuredProvider):
                        self.agents = StructuredProvider(
                            self.config,
                            self.settings.prompt_dir,
                            transport=self.agents.transport,
                            approved_profiles=self.agents.approved_profiles,
                        )
                    clock = ActiveRunClock(self.db, run_id)
                    self.clocks[run_id] = clock
                    await clock.start()
                    try:
                        payload = await answers.synthesize_research(c, coverage, prepared=prepared)
                    finally:
                        await clock.pause()
                        self.clocks.pop(run_id, None)
                        async with self.db.transaction() as session:
                            task = cast(ResearchTask, await session.get(ResearchTask, task_id))
                            ids = (
                                set(
                                    await session.scalars(
                                        select(AgentExecution.id).where(
                                            AgentExecution.run_id == run_id,
                                            AgentExecution.task_id == task_id,
                                        )
                                    )
                                )
                                - existing_ids
                            )
                            await self._settle(
                                session,
                                project_id,
                                run_id,
                                task,
                                allocation=allocation,
                                operation_key=operation_key,
                                execution_ids=ids,
                            )
                            run = cast(ResearchRun, await session.get(ResearchRun, run_id))
                            entries = dict(run.provenance["report_operations"])
                            record = {**entries[operation_key], "status": "settled"}
                            usage = await session.scalar(
                                select(UsageRecord).where(
                                    UsageRecord.run_id == run_id,
                                    UsageRecord.operation_key == operation_key,
                                )
                            )
                            if usage:
                                record.update(
                                    accounting_status="unreconciled"
                                    if usage.details.get("unknown_cost")
                                    else "complete",
                                    usage_complete=usage.details.get("usage_complete", False),
                                    settled_cost=str(usage.cost),
                                    cost_kind=usage.cost_kind,
                                )
                            latest = await session.scalar(
                                select(Artifact)
                                .where(
                                    Artifact.run_id == run_id,
                                    Artifact.task_id == task_id,
                                    Artifact.kind == "factual_research_synthesis",
                                )
                                .order_by(Artifact.created_at.desc())
                                .limit(1)
                            )
                            if latest:
                                record["result_artifact"] = {
                                    "location": latest.location,
                                    "content_hash": latest.content_hash,
                                }
                            entries[operation_key] = record
                            run.provenance = {**run.provenance, "report_operations": entries}
                    async with self.db.transaction() as session:
                        dispatched = await cumulative_model_dispatches(session, run_id, task_id)
                    return {**manifest, "result": payload, "paid_calls": dispatched - used}
                finally:
                    await connection.execute(
                        text("SELECT pg_advisory_unlock(:key)"), {"key": lock_id}
                    )
                    await connection.commit()
        finally:
            self.config, self.agents = original_config, original_provider
            self.report_operation_key = None

    def _protected_writer(self, role: str) -> ModelProfile | None:
        policy = self.config.acquisition.question_driven
        if (
            role in {"acquisition_writer", "acquisition_snapshot"}
            or not policy
            or not policy.enabled
        ):
            return None
        if "report" in policy.protected_stages:
            limit = policy.stages["report"]
            if limit.max_model_calls and limit.max_cost_usd:
                return self.config.models.get(self.config.agents.get("acquisition_writer", ""))
        return None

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
            elapsed = await self._active_elapsed(run)
            if elapsed >= self.config.limits.max_seconds:
                raise ExecutionDeadlineError("Run duration limit reached")
            if role in {"acquisition_snapshot", "acquisition_fetch"}:
                return
            if role != "acquisition_search":
                count = await cumulative_model_dispatches(session, run_id, task_id)
                profile = self.config.models.get(self.config.agents.get(role, ""))
                context = (request or {}).get("context", {})
                reserved = reserved_coverage_calls(context)
                if task_id is not None and self._protected_writer(role):
                    reserved += 1
                if count + 1 + reserved > self.config.acquisition.max_model_calls:
                    raise BudgetExhausted(
                        "Investigation model-call ceiling cannot cover the next bounded operation "
                        "and protected coverage reassessment and reporting capacity"
                    )
            task = await TaskRepository(session, project_id).get(task_id) if task_id else None
            report_allocation = self._report_allocation(
                run, task_id, role, (request or {}).get("context", {})
            )
            pending = await unsettled_executions(session, run_id, task.id if task else None)
            measured = [
                await execution_components(session, row, unsettled_only=True) for row in pending
            ]
            if any(unknown for _, unknown in measured):
                raise BudgetExhausted(
                    "Unreconciled provider dispatch requires receipt recovery before further spending"
                )
            consumed = float(combine([component for component, _ in measured]).exposure)
            if role == "acquisition_search":
                if task_id is None:
                    raise ValueError("Search requires an investigation task")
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
                # A search is useful only if the resulting material can still
                # receive extraction and independent verification. Use durable
                # lineage counters and the same standard-rate output ceilings.
                roles = {"extraction": "acquisition_extractor", "verification": "verifier"}
                if any(
                    self.config.agents.get(role_name) not in self.config.models
                    for role_name in roles.values()
                ):
                    raise BudgetExhausted(
                        "Search requires configured downstream extraction and verification models"
                    )
                profiles = {
                    stage: self.config.models[self.config.agents[agent]]
                    for stage, agent in roles.items()
                }
                policy = self.config.acquisition.question_driven
                if policy and policy.enabled:
                    usage = await ResearchStageBudget(policy).snapshot(
                        session, project_id=project_id, run_id=run_id, task_id=task_id
                    )
                    floors = {
                        stage: ResearchStageBudget.model_ceiling({}, profile)
                        for stage, profile in profiles.items()
                    }
                    for stage, floor in floors.items():
                        if stage not in policy.stages:
                            raise BudgetExhausted(
                                f"Search requires a downstream {stage} allocation"
                            )
                        used_stage, limit = usage["stages"][stage], policy.stages[stage]
                        if (
                            used_stage["model_calls"] >= limit.max_model_calls
                            or used_stage["cost"] + floor > limit.max_cost_usd
                        ):
                            raise BudgetExhausted(
                                f"Search deferred: no downstream {stage} capacity"
                            )
                    protected = sum(
                        max(
                            Decimal(0),
                            policy.stages[name].max_cost_usd - usage["stages"][name]["cost"],
                        )
                        for name in policy.protected_stages
                        if name not in profiles
                    )
                    if consumed + cost + float(sum(floors.values()) + protected) > allocation:
                        raise BudgetExhausted("Search cannot fund minimum downstream processing")
                used_calls = await cumulative_model_dispatches(session, run_id, task_id)
                final_calls = int((request or {}).get("coverage_required_calls", 0))
                if (
                    used_calls + len(profiles) + final_calls
                    > self.config.acquisition.max_model_calls
                ):
                    raise BudgetExhausted(
                        "Search cannot leave model calls for downstream processing"
                    )
                timeout = max((profile.timeout for profile in profiles.values()), default=0)
                if final_calls:
                    timeout += (
                        final_calls
                        * self.config.models[self.config.acquisition.coverage_profile].timeout
                    )
                if (
                    min(
                        self.config.limits.max_seconds - elapsed,
                        self.config.research.timeout
                        - await investigation_active_seconds(session, run_id, task_id),
                    )
                    < timeout
                ):
                    raise ExecutionDeadlineError(
                        "Search cannot leave time for downstream processing"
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
            if profile.input_per_million <= 0 or profile.output_per_million <= 0:
                raise BudgetExhausted(
                    "Paid structured calls require explicit nonzero estimated model pricing"
                )
            input_bound = (
                (
                    len(json.dumps(request.get("context", {}), ensure_ascii=False).encode())
                    + len((request.get("system_prompt") or "").encode())
                    + len(json.dumps(request.get("response_schema", {})).encode())
                    + 2048
                )
                if request
                else (
                    profile.max_context_chars * 4
                    + len(run.provenance.get("prompts", {}).get(role, "").encode())
                    + len(json.dumps(schema.model_json_schema()).encode())
                    + 8000
                )
            )
            worst_case = (
                input_bound * profile.input_per_million
                + profile.max_output_tokens * profile.output_per_million
            ) / 1_000_000
            allocation = (
                float(report_allocation)
                if report_allocation is not None
                else float(task.provenance.get("reservation", task.estimated_cost))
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
            if role != "acquisition_writer":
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

    def _report_allocation(
        self,
        run: ResearchRun,
        task_id: uuid.UUID | None,
        role: str,
        context: dict[str, Any],
    ) -> Decimal | None:
        key = context.get("_report_operation_key")
        if key is None:
            return None
        approved = run.provenance.get("report_operations", {}).get(key, {})
        profile = self.config.models[self.config.agents.get("acquisition_writer", "")]
        policy = self.config.acquisition.question_driven
        if (
            key != self.report_operation_key
            or role != "acquisition_writer"
            or approved.get("task_id") != str(task_id)
            or approved.get("status") != "reserved"
            or approved.get("model_profile") != profile.model_dump(mode="json")
            or policy is None
            or approved.get("report_stage_limit_usd") != str(policy.stages["report"].max_cost_usd)
        ):
            raise BudgetExhausted("Synthesis-only operation lacks its reviewed reservation")
        return Decimal(approved["allocation"])

    async def agent_request(
        self,
        run_id: uuid.UUID,
        role: str,
        schema: type[T],
        context: dict[str, Any],
        *,
        lossless: bool = False,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Pack the exact normal provider request without dispatch or persistence."""
        context = dict(context)
        if self.report_operation_key:
            if role != "acquisition_writer":
                raise ValueError("Synthesis-only execution prohibits other model roles")
            context["_report_operation_key"] = self.report_operation_key
        if self.config.workflow.research_only and role in {"analyst", "director", "synthesis"}:
            raise ValueError(
                "Research-only execution prohibits commercial analysis and strategic synthesis"
            )
        async with self.db.transaction() as session:
            run = await session.get(ResearchRun, run_id)
            assert run
            prompt = run.provenance.get("prompts", {}).get(role)
            remaining_seconds = max(
                0.0,
                self.config.limits.max_seconds - await self._active_elapsed(run),
            )
        if self.config.workflow.research_only:
            from research_engine.providers.openai import prompt_for as scope_prompt

            if role == "critic":
                prompt = scope_prompt("critic_research_only")
            prompt = (
                (prompt or scope_prompt(role, self.settings.prompt_dir))
                + "\nCURRENT AUTHORIZED SCOPE: Factual research only. Challenge factual support, source authority, contrary original evidence, missing coverage, dates, scope and independence. Do not evaluate commercial attractiveness, recommend a business route or propose strategic/business decisions. Minimise personal information; no personal contact/identity datasets. Respect source quotation, retention and redistribution flags. Project commercial planning instructions are outside this execution's scope."
            )
        prompt = (prompt or prompt_for(role, self.settings.prompt_dir)) + (
            "\nCANONICAL EVIDENCE PROCESSING: The requested schema is authoritative. Select only supplied persistent passage/evidence/claim IDs; the application binds original text. Never reproduce source quotations in reference fields. Return every required item independently; report incomplete/overflow honestly rather than omit material information. Use exact operational jurisdiction IDs separately from legal origin. Follow explicit correction feedback without relaxing evidence or source permissions. Reporting statements must identify their exact supporting IDs and verified/provisional status."
        )
        if role in {"director", "critic"}:
            context["technical_evidence_policy"] = (
                "Contradictory evidence requires verified supporting and opposing original passages for the same claim. Distinguish unsupported_claim, missing_evidence, retrieval_failure and incomplete_coverage using gaps. Retry original coverage before redundant followups. All information_value scores use 0–1. Use only task_action_registry valid_actions. Technical execution failure is not evidence against a business opportunity; preserve the original research questions and requirements."
            )
        assignment = self.config.agents.get(role)
        profiles = [self.config.models[assignment]] if assignment else []
        if profiles and profiles[0].fallbacks:
            raise ValueError(
                "Automatic model fallback is disabled; select an explicitly approved profile"
            )
        cap = min([p.max_context_chars for p in profiles] or [30000])
        if lossless or role.startswith("acquisition_"):
            context_chars = len(json.dumps(context, ensure_ascii=False))
            if context_chars > cap - 500:
                raise ApplicationContextError(
                    "Complete evidence context exceeds model profile; use smaller whole-passage batches",
                    context_chars,
                    cap - 500,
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
        context["_semantic_repair_managed"] = True
        # Copy before adding private runtime fields to the provider context.
        request["context"] = {
            k: v for k, v in context.items() if k not in {"_system_prompt", "_remaining_seconds"}
        }
        return request, context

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
        repair_context: Callable[[T | None, dict[str, Any], int], dict[str, Any] | None]
        | None = None,
    ) -> T:
        request, context = await self.agent_request(
            run_id, role, schema, context, lossless=lossless
        )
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
            provider_context=context,
            repair_context=repair_context,
        )

    async def _strategic_stage(self, project_id: uuid.UUID, run_id: uuid.UUID, stage: str) -> None:
        if self.config.workflow.research_only:
            return  # Research-only scope has no business strategy or Director dispatch.
        from research_engine.db.models import UsageRecord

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
            if await session.scalar(
                select(UsageRecord.id).where(
                    UsageRecord.run_id == run_id,
                    UsageRecord.operation_key == event_key,
                )
            ):
                return  # A settled terminal attempt cannot spend again under the same ledger key.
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
                await self._settle(
                    session,
                    project_id,
                    run_id,
                    None,
                    allocation=allocation,
                    operation_key=event_key,
                    execution_ids={execution.id} if execution else set(),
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
            await self._settle(
                session,
                project_id,
                run_id,
                None,
                allocation=allocation,
                operation_key=event_key,
                execution_ids={execution.id},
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
        except Exception:
            async with self.db.transaction() as session:
                execution = await session.scalar(
                    select(AgentExecution).where(
                        AgentExecution.run_id == run_id,
                        AgentExecution.operation_key == f"None:{key}",
                    )
                )
                await self._settle(
                    session,
                    project_id,
                    run_id,
                    None,
                    allocation=allocation,
                    operation_key=key,
                    execution_ids={execution.id} if execution else set(),
                )
            return
        async with self.db.transaction() as session:
            receipt = await session.scalar(
                select(AgentExecution).where(
                    AgentExecution.run_id == run_id, AgentExecution.operation_key == f"None:{key}"
                )
            )
            assert receipt
            await self._settle(
                session,
                project_id,
                run_id,
                None,
                allocation=allocation,
                operation_key=key,
                execution_ids={receipt.id},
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
                    task, _ = await repo.add(
                        objective.text,
                        objective_id=objective.id,
                        reason="Explicit objective-to-task bypass",
                        estimated_cost=Decimal(str(self.config.limits.task_cost)),
                        completion_criteria=objective.acceptance_criteria
                        or "Source-backed coverage",
                    )
                    task.provenance = {
                        **task.provenance,
                        "evidence_requirements": [
                            c["text"] for c in objective.provenance.get("acceptance_criteria", [])
                        ],
                    }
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
                required_seconds = (
                    self.config.research.timeout
                    - await investigation_active_seconds(session, run_id, task.id)
                )
                if (
                    required_seconds <= 0
                    or self.config.limits.max_seconds - elapsed < required_seconds
                ):
                    continue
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
                allocation = await reservation_estimate(
                    session,
                    project_id,
                    scoped_configuration(self.config, run.provenance.get("project_config", {})),
                    task.estimated_cost,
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
        """Run one task attempt as a pipeline investigation (``workflow.investigation``)."""
        async with self.db.transaction() as session:
            task = await TaskRepository(session, project_id).get(task_id)
            if task.status != "running":
                return
            run = await session.get(ResearchRun, run_id)
            assert run
            pc = ProjectResearchConfig.model_validate(run.provenance.get("project_config", {}))
            reservation = Decimal(str(task.provenance.get("reservation", task.estimated_cost)))
            attempt = task.attempt_count
            failure: ConfigError | None = None
            try:
                brief, profiles = task_brief(self.config, pc, task, reservation)
                task.provenance = {
                    **task.provenance,
                    "effective_research_brief": brief_record(brief),
                }
            except ConfigError as error:
                failure = error
        try:
            if failure is not None:
                raise failure
            outcome = await self.investigations.run(
                brief,
                profiles,
                self.investigation_ports(brief, profiles),
                Scope(run_id, task_id, attempt),
                self.config.accounting.search_usd_per_credit,
            )
            await self._research_result(project_id, run_id, task_id, attempt, outcome)
        except Exception as exc:
            async with self.db.transaction() as session:
                task = await TaskRepository(session, project_id).get(task_id)
                if task.status != "running":
                    return
                transition(task, "blocked")
                task.error = f"{type(exc).__name__}: {exc}"
                task.provenance = {
                    **task.provenance,
                    "failure": {
                        "technical_execution_failure": True,
                        "category": "research_processing",
                        "error_type": type(exc).__name__,
                        "message": str(exc),
                    },
                }
                await settle_investigation(session, project_id, run_id, task, attempt)
                await self._request_review(
                    session,
                    project_id,
                    run_id,
                    f"research-error:{task_id}:{task.version}",
                    "Research processing stopped; inspect the saved operation before continuing",
                    {
                        "task_id": str(task_id),
                        "research_only": True,
                        "failure": task.provenance["failure"],
                    },
                )
                session.add(
                    AuditEvent(
                        project_id=project_id,
                        run_id=run_id,
                        task_id=task_id,
                        actor="workflow",
                        event="task_failed",
                        details=task.provenance["failure"],
                    )
                )

    async def _research_result(
        self,
        project_id: uuid.UUID,
        run_id: uuid.UUID,
        task_id: uuid.UUID,
        attempt: int,
        outcome: TaskOutcome,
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
            critique: dict[str, Any] = {}  # The pipeline has no separate critique stage.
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
            await settle_investigation(session, project_id, run_id, task, attempt)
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

    async def _settle(
        self,
        session: Any,
        project_id: uuid.UUID,
        run_id: uuid.UUID,
        task: ResearchTask | None,
        attempt: int = 0,
        result: ResearchResult | None = None,
        *,
        allocation: Decimal | None = None,
        operation_key: str | None = None,
        execution_ids: set[uuid.UUID] | None = None,
    ) -> None:
        task_id = task.id if task else None
        if task is None and (allocation is None or operation_key is None):
            raise ValueError("Run-level settlement requires its explicit allocation and ledger key")
        await TaskRepository(session, project_id).project_lock()
        executions = await unsettled_executions(session, run_id, task_id)
        if execution_ids is not None:
            executions = [e for e in executions if e.id in execution_ids]
        billed: dict[str, dict[str, Any]] = {}
        measured = []
        summaries: list[dict[str, Any]] = []
        for execution in executions:
            dispatches: dict[str, dict[str, Any]] = {}
            measured.append(
                await execution_components(
                    session, execution, unsettled_only=True, billed=dispatches
                )
            )
            billed.update(dispatches)
            receipts = (
                list(dispatches.values())
                if execution.provenance.get("dispatch_attempt")
                else execution.provenance.get("usage_receipts", [])
            )
            summaries.append(
                {"execution_id": str(execution.id), "agent": execution.agent, "receipts": receipts}
            )

        components = combine([part for part, _ in measured])
        if allocation is None:
            assert task is not None
            allocation = Decimal(str(task.provenance.get("reservation", task.estimated_cost)))
        if operation_key is None:
            assert task is not None
            operation_key = (
                task.provenance.get("processing_settlement_key") or f"{task.id}:attempt:{attempt}"
            )
        if any(unbounded for _, unbounded in measured):
            components = interrupted_components(components, allocation, self.config.accounting)
        await BudgetManager(session, project_id).settle(
            run_id,
            task_id,
            allocation,
            components.exposure,
            operation_key=operation_key,
            provider="evidence-first",
            cost_kind="reported" if components.confirmed == components.exposure else "estimated",
            details={
                "accounting": components.model_dump(mode="json"),
                "charged_execution_ids": [str(e.id) for e in executions],
                "charged_operation_keys": [f"{e.id}:retry:{e.retry_count}" for e in executions],
                "charged_dispatch_ids": sorted(billed),
                "operation_receipts": summaries,
                "actual_known_cost": float(components.confirmed),
                "actual_cost": float(components.confirmed)
                if components.confirmed == components.exposure
                else None,
                "unknown_cost": bool(components.unknown_components),
                "usage_complete": not components.unknown_components,
                "conservative_allocation_charge": any(unbounded for _, unbounded in measured),
            },
            input_tokens=sum(
                int(r.get("input_tokens") or 0) for item in summaries for r in item["receipts"]
            ),
            output_tokens=sum(
                int(r.get("output_tokens") or 0) for item in summaries for r in item["receipts"]
            ),
        )
        if task is not None:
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
            if pc.planning.enabled and not self.config.workflow.research_only and initial is None:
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
                    if run.provenance.get("execution_protocol") != "canonical-v1":
                        raise ValueError(
                            "Historical investigation is archived and readable/exportable; create a fresh canonical run"
                        )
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
                    if any(
                        p.review_status != "trusted"
                        for p in (
                            policy.acquisition_permissions or self.config.acquisition.permissions
                        )
                    ):
                        raise ValueError(
                            "Approve the pending source-policy review before any live dispatch"
                        )
                    project_id = run.project_id
                    pending = 0
                    if resume:
                        pending = int(
                            await session.scalar(
                                select(func.count())
                                .select_from(HumanReview)
                                .where(
                                    HumanReview.run_id == run_id, HumanReview.status == "pending"
                                )
                            )
                            or 0
                        )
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
                    if pending:
                        # An export can fail after research, settlement and its
                        # factual review were committed. Finish only that failed
                        # execute checkpoint, then stop at the unchanged gate.
                        selected = snapshot.values.get("selected", [])
                        settled = bool(
                            self.config.workflow.research_only
                            and snapshot.next == ("execute",)
                            and not snapshot.interrupts
                            and any(t.name == "execute" and t.error for t in snapshot.tasks)
                            and snapshot.values.get("run_id") == str(run_id)
                            and snapshot.values.get("project_id") == str(project_id)
                            and selected
                        )
                        async with self.db.transaction() as session:
                            for key in selected if settled else []:
                                task = await session.get(ResearchTask, uuid.UUID(key))
                                usage = await session.scalar(
                                    select(UsageRecord).where(
                                        UsageRecord.run_id == run_id,
                                        UsageRecord.task_id == uuid.UUID(key),
                                        UsageRecord.operation_key
                                        == f"{key}:attempt:{task.attempt_count if task else 0}",
                                    )
                                )
                                if (
                                    task is None
                                    or task.project_id != project_id
                                    or task.provenance.get("run_id") != str(run_id)
                                    or task.status not in {"completed", "blocked"}
                                    or not task.provenance.get("knowledge_committed")
                                    or usage is None
                                    or not usage.details.get("usage_complete")
                                    or usage.details.get("unknown_cost")
                                    or await unsettled_executions(session, run_id, task.id)
                                ):
                                    settled = False
                                    break
                                executions = await session.scalars(
                                    select(AgentExecution).where(
                                        AgentExecution.run_id == run_id,
                                        AgentExecution.task_id == task.id,
                                    )
                                )
                                for execution in executions:
                                    components, unknown = await execution_components(
                                        session, execution
                                    )
                                    if (
                                        execution.status in {"started", "running"}
                                        or unknown
                                        or components.unknown_components
                                    ):
                                        settled = False
                                        break
                                if not settled:
                                    break
                            reservations = await session.scalar(
                                select(func.count())
                                .select_from(ResearchBudget)
                                .where(
                                    ResearchBudget.project_id == project_id,
                                    ResearchBudget.scope_id.in_(
                                        [project_id, run_id, *[uuid.UUID(key) for key in selected]]
                                    ),
                                    ResearchBudget.reserved != 0,
                                )
                            )
                        if not settled or reservations:
                            raise ValueError("Resolve pending reviews before resuming")
                    clock = ActiveRunClock(self.db, run_id)
                    self.clocks[run_id] = clock
                    await clock.start()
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
