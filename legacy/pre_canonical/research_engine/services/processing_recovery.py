"""Receipt-only recovery of failed evidence persistence; never launches research.

Packed agent inputs are navigation snapshots, not substitute source originals.
Unretained originals and missing verifier receipts therefore stay unsupported.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import select, text

from research_engine.agents.schemas import Extraction, Verification
from research_engine.config import Configuration
from research_engine.db.models import AgentExecution, AuditEvent, ResearchRun, Source
from research_engine.project_config import ProjectResearchConfig
from research_engine.providers.openai import strict_schema
from research_engine.services.accounting import task_components, unsettled_executions
from research_engine.services.budgets import BudgetManager
from research_engine.services.knowledge import passage_present, persist_extraction
from research_engine.services.retrieval import canonical_url, extract_text
from research_engine.services.runtime import ActiveRunClock
from research_engine.services.tasks import TaskRepository, transition
from research_engine.workers.base import WorkerResult

if TYPE_CHECKING:
    from research_engine.workflow.engine import Engine


@dataclass
class RecoveryInput:
    project_id: uuid.UUID
    result: WorkerResult
    extraction: Extraction
    checks: dict[str, dict[str, Any]]
    sources: dict[str, Source]
    context: dict[str, Any]
    manifest: dict[str, Any]


async def inspect_processing(
    engine: Engine, run_id: uuid.UUID, task_id: uuid.UUID
) -> RecoveryInput:
    async with engine.db.transaction() as session:
        run = await session.get(ResearchRun, run_id)
        if (
            run is None
            or run.status not in {"completed", "paused", "review"}
            or run.active_started_at
        ):
            raise ValueError("Processing recovery requires an idle completed/paused/review run")
        if Configuration.model_validate(run.settings) != engine.config:
            raise ValueError("Processing recovery requires the original frozen configuration")
        other_active = await session.scalar(
            select(ResearchRun.id).where(
                ResearchRun.project_id == run.project_id,
                ResearchRun.id != run_id,
                ResearchRun.status.in_(["created", "running", "paused", "review"]),
            )
        )
        if other_active:
            raise ValueError("Another project run is active; do not mix processing histories")
        task = await TaskRepository(session, run.project_id).get(task_id)
        if task.provenance.get("run_id") != str(run_id) or task.provenance.get("superseded_by"):
            raise ValueError("Task does not belong to this run or has been superseded")
        if task.error != "UnsafeURL" and not task.provenance.get("processing_recovery"):
            raise ValueError("Recovery is limited to the diagnosed UnsafeURL processing failure")
        operations = list(
            await session.scalars(
                select(AgentExecution).where(
                    AgentExecution.run_id == run_id, AgentExecution.task_id == task_id
                )
            )
        )
        if any(e.status == "started" for e in operations):
            raise ValueError("Uncertain operations require human reconciliation before recovery")
        prefix = (
            f"epoch:{task.provenance['investigation_epoch']}:"
            if task.provenance.get("investigation_epoch")
            else ""
        )
        by_key = {e.operation_key: e for e in operations}
        worker = by_key.get(f"{prefix}{task_id}:worker")
        extractor = by_key.get(f"{prefix}{task_id}:extract")
        if (
            not worker
            or not extractor
            or worker.status != "completed"
            or extractor.status != "completed"
        ):
            raise ValueError("Completed worker and extraction receipts are required")
        assert worker.output and extractor.output
        result = WorkerResult.model_validate_json(
            engine.artifacts.read(
                run.project_id, worker.output["artifact_location"], worker.output["content_hash"]
            )
        )
        if result.status != "completed":
            raise ValueError("Partial worker artifacts cannot use completed-processing recovery")
        if result.provider != "synthetic":
            brief_hash = hashlib.sha256(
                json.dumps(
                    task.provenance.get("effective_worker_brief", {}), sort_keys=True
                ).encode()
            ).hexdigest()
            profile = engine.config.models[engine.config.agents["researcher"]]
            if (
                result.usage.get("effective_brief_hash") != brief_hash
                or result.model != profile.model
                or result.provider != profile.provider
            ):
                raise ValueError(
                    "Worker artifact model or original brief provenance is incompatible"
                )
            pc = ProjectResearchConfig.model_validate(run.provenance.get("project_config", {}))
            brief = task.provenance.get("effective_worker_brief", {})
            configuration: dict[str, Any] = next(
                (
                    e
                    for e in result.diagnostics.get("events", [])
                    if e.get("event") == "configuration"
                ),
                {},
            )
            if (
                brief.get("methodology") != pc.methodology.model_dump(mode="json")
                or brief.get("evidence_policy") != pc.evidence_policy.model_dump(mode="json")
                or task.provenance.get("worker_prompt_hash")
                != run.provenance.get("prompt_hashes", {}).get("researcher")
                or configuration.get("source") != engine.config.research.source
                or configuration.get("context_filter") != engine.config.research.context_filter
                or configuration.get("curate_sources") != engine.config.research.curate_sources
            ):
                raise ValueError("Worker methodology, source mode or prompt compatibility failed")
        extraction = Extraction.model_validate(extractor.output)
        witnesses = []

        def request_for(operation: AgentExecution, role: str, schema: Any) -> dict[str, Any]:
            artifact = operation.provenance["request_artifact"]
            raw = engine.artifacts.read(
                run.project_id, artifact["location"], artifact["content_hash"]
            )
            request = json.loads(raw)
            profile = engine.config.models.get(engine.config.agents.get(role, ""))
            prompt = run.provenance.get("prompts", {}).get(role)
            if (
                request.get("role") != role
                or request.get("profile") != engine.config.agents.get(role)
                or request.get("model") != (profile.model if profile else None)
                or request.get("provider") != (profile.provider if profile else None)
                or request.get("system_prompt") != prompt
                or request.get("prompt_hash") != hashlib.sha256((prompt or "").encode()).hexdigest()
                or request.get("response_schema") != strict_schema(schema)
            ):
                raise ValueError(
                    "Archived operation is incompatible with frozen model/prompt/schema"
                )
            witnesses.append(
                {"execution_id": str(operation.id), "request_hash": artifact["content_hash"]}
            )
            return dict(request["context"])

        packed = request_for(extractor, "extractor", Extraction)
        if packed.get("query") != task.text or packed.get("task_id") != str(task.id):
            raise ValueError("Archived extraction does not match the original research question")
        sources: dict[str, Source] = {}
        originals: dict[str, str] = {}
        source_hashes = {}
        for candidate in result.sources[:30]:
            try:
                url = canonical_url(candidate.url)
            except ValueError:
                continue
            record = await session.scalar(
                select(Source).where(
                    Source.project_id == run.project_id, Source.canonical_url == url
                )
            )
            if record:
                sources[url] = record
                source_hashes[url] = record.content_hash
                if record.document_location and record.content_hash:
                    raw = engine.documents.read(
                        run.project_id, record.document_location, record.content_hash
                    )
                    originals[url] = extract_text(raw)[:80000]
        checks: dict[str, dict[str, Any]] = {}
        reused = []
        rejected = []
        for i, claim in enumerate(extraction.claims):
            for j, evidence in enumerate(claim.evidence):
                key = f"{i}:{j}"
                try:
                    url = canonical_url(evidence.source_url)
                except ValueError as exc:
                    issue = {
                        "source_url": evidence.source_url,
                        "source_status": "rejected",
                        "rationale": str(exc),
                        "verified": False,
                    }
                    checks[key] = issue
                    rejected.append({"reference": key, **issue})
                    continue
                verdicts = []
                receipts = []
                for n in range(engine.config.workflow.verification_passes):
                    suffix = "" if n == 0 else f":pass:{n + 1}"
                    op = by_key.get(f"{prefix}{task_id}:verify:{key}{suffix}")
                    if op is None or op.status != "completed":
                        continue
                    role = (
                        "verifier_secondary"
                        if n and "verifier_secondary" in engine.config.agents
                        else "verifier"
                    )
                    archived = request_for(op, role, Verification)
                    if (
                        archived.get("claim") != claim.model_dump(mode="json")
                        or archived.get("excerpt") != evidence.excerpt
                        or archived.get("stance") != evidence.stance
                    ):
                        raise ValueError(
                            "Verification receipt does not match the extracted claim/reference"
                        )
                    verdicts.append(Verification.model_validate(op.output))
                    receipts.append(str(op.id))
                source = sources.get(url)
                # A model verdict alone cannot authenticate an unavailable original.
                verified = (
                    claim.kind == "direct"
                    and not url.startswith("https://documents.invalid/")
                    and source is not None
                    and source.retrieval_status == "retrieved"
                    and passage_present(evidence.excerpt, originals.get(url, ""))
                    and len(verdicts) == engine.config.workflow.verification_passes
                    and all(
                        v.supported
                        and v.scope_matches
                        and v.time_matches
                        and v.jurisdiction_matches
                        for v in verdicts
                    )
                )
                checks[key] = {
                    "verified": verified,
                    "passes": [v.model_dump() for v in verdicts],
                    "reused_execution_ids": receipts,
                    "source_content_hash": source.content_hash if source else None,
                    "original_retained": url in originals,
                    "rationale": "; ".join(v.rationale for v in verdicts)
                    if verdicts
                    else "No completed verifier receipt; original passage not established from retained originals",
                }
                reused.extend(receipts)
        manifest = {
            "run_id": str(run_id),
            "task_id": str(task_id),
            "stage": "evidence_persistence",
            "config_hash": run.config_hash,
            "worker_artifact_hash": worker.output["content_hash"],
            "extraction_hash": hashlib.sha256(extraction.model_dump_json().encode()).hexdigest(),
            "worker_execution_id": str(worker.id),
            "extractor_execution_id": str(extractor.id),
            "reused_verifications": reused,
            "request_artifacts": witnesses,
            "source_hashes": source_hashes,
            "claims": len(extraction.claims),
            "rejected_references": rejected,
            "paid_calls": 0,
            "network_requests": 0,
            "missing_originals_remain_unsupported": True,
        }
        return RecoveryInput(
            run.project_id,
            result,
            extraction,
            checks,
            sources,
            {
                "query": task.text,
                "task_id": str(task.id),
                "depth": task.depth,
                "sources": [],
                "report": result.report,
            },
            manifest,
        )


async def recover_processing(
    engine: Engine,
    run_id: uuid.UUID,
    task_id: uuid.UUID,
    *,
    apply: bool = False,
    allow_paid: bool = False,
) -> dict[str, Any]:
    if allow_paid and not apply:
        raise ValueError("--allow-paid requires --apply")
    lock_id = int.from_bytes(hashlib.sha256(run_id.bytes).digest()[:8], "big", signed=True)
    async with engine.db.engine.connect() as connection:
        locked = await connection.scalar(
            text("SELECT pg_try_advisory_lock(:key)"), {"key": lock_id}
        )
        await connection.commit()
        if not locked:
            raise ValueError("Run is already being driven by another process")
        try:
            recovery = await inspect_processing(engine, run_id, task_id)
            if not apply:
                return {**recovery.manifest, "applied": False}
            async with engine.db.transaction() as session:
                repo = TaskRepository(session, recovery.project_id)
                await repo.project_lock()
                task = await repo.get(task_id)
                if not task.provenance.get("knowledge_committed"):
                    evidence = await persist_extraction(
                        session, task, recovery.extraction, recovery.sources, recovery.checks
                    )
                    task.provenance = {
                        **task.provenance,
                        "knowledge_committed": True,
                        "evidence_ids": [str(e.id) for e in evidence],
                    }
                    session.add(
                        AuditEvent(
                            project_id=recovery.project_id,
                            run_id=run_id,
                            task_id=task_id,
                            actor="human",
                            event="processing_artifacts_recovered",
                            details=recovery.manifest,
                        )
                    )
                task.provenance = {**task.provenance, "processing_recovery": recovery.manifest}
                if not allow_paid or task.status == "completed":
                    return {
                        **recovery.manifest,
                        "applied": True,
                        "status": task.status,
                        "next_stage": "critic_and_decision_analysis",
                        "paid_calls": 0,
                    }
                if task.status not in {"blocked", "failed"}:
                    raise ValueError("Only the failed processing attempt may be continued")
                token = str(uuid.uuid4())
                allocation = Decimal(str(engine.config.accounting.minimum_task_reservation))
                await BudgetManager(session, recovery.project_id).reserve(
                    run_id, task_id, allocation
                )
                session.add(
                    AuditEvent(
                        project_id=recovery.project_id,
                        run_id=run_id,
                        task_id=task_id,
                        actor="human",
                        event="processing_continuation_started",
                        details={
                            "original_status": task.status,
                            "original_error": task.error,
                            "attempt_count": task.attempt_count,
                            "wave_unchanged": True,
                            "token": token,
                        },
                    )
                )
                if task.status == "blocked":
                    transition(task, "pending")
                transition(task, "running")
                task.provenance = {
                    **task.provenance,
                    "reservation": str(allocation),
                    "processing_settlement_key": f"{task_id}:processing:{token}",
                }
                attempt = task.attempt_count
                run = await session.get(ResearchRun, run_id)
                assert run
                pc = ProjectResearchConfig.model_validate(run.provenance.get("project_config", {}))
                original_status, original_stop = run.status, run.stop_reason
                # Prevent a new project run racing this isolated post-processing phase.
                # The graph's checkpoint, terminal history and wave counter stay intact.
                run.status, run.stop_reason = "paused", "processing_recovery"
            clock = ActiveRunClock(engine.db, run_id)
            engine.clocks[run_id] = clock
            try:
                await clock.start()
                await engine._review_task(
                    recovery.project_id,
                    run_id,
                    task_id,
                    attempt,
                    recovery.result,
                    recovery.extraction,
                    recovery.checks,
                    recovery.context,
                    pc,
                )
            except Exception as exc:
                async with engine.db.transaction() as session:
                    repo = TaskRepository(session, recovery.project_id)
                    await repo.project_lock()
                    task = await repo.get(task_id)
                    components = await task_components(
                        session, run_id, task_id, engine.config, failed=True, allocation=allocation
                    )
                    executions = await unsettled_executions(session, run_id, task_id)
                    await BudgetManager(session, recovery.project_id).settle(
                        run_id,
                        task_id,
                        allocation,
                        components.exposure,
                        operation_key=f"{task_id}:processing:{token}",
                        provider="unknown",
                        details={
                            "accounting": components.model_dump(mode="json"),
                            "charged_operation_keys": [
                                f"{e.id}:retry:{e.retry_count}" for e in executions
                            ],
                        },
                    )
                    if task.status == "running":
                        transition(task, "blocked")
                    task.provenance = {
                        k: v for k, v in task.provenance.items() if k != "processing_settlement_key"
                    }
                    session.add(
                        AuditEvent(
                            project_id=recovery.project_id,
                            run_id=run_id,
                            task_id=task_id,
                            actor="workflow",
                            event="processing_continuation_failed",
                            details={
                                "token": token,
                                "error_type": type(exc).__name__,
                                "research_and_extraction_repeated": False,
                            },
                        )
                    )
                raise
            finally:
                try:
                    await clock.pause()
                finally:
                    engine.clocks.pop(run_id, None)
                    async with engine.db.transaction() as session:
                        run = await session.get(ResearchRun, run_id)
                        assert run
                        if run.status == "paused":
                            run.status, run.stop_reason = original_status, original_stop
            return {
                **recovery.manifest,
                "applied": True,
                "continued": True,
                "paid_stages": ["critic", "analyst"],
                "new_research_wave": False,
            }
        finally:
            await connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": lock_id})
            await connection.commit()
