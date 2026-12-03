"""Evidence-first investigation controller; all paid work uses durable operation receipts."""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import httpx
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError

from research_engine.acquisition_config import AcquisitionConfig, AcquisitionScope
from research_engine.agents.acquisition import (
    CoverageAssessment,
    FetchReceipt,
    InvestigationInput,
    PassageVerification,
    ResearchNarrative,
    SearchPage,
    SearchPlan,
    SearchQuery,
    SourceExtraction,
)
from research_engine.agents.schemas import Critique
from research_engine.db.models import (
    AcquisitionDocument,
    AgentExecution,
    Artifact,
    Claim,
    Evidence,
    Finding,
    ResearchRun,
    ResearchTask,
    Source,
    SourceDocument,
    SourcePassage,
)
from research_engine.project_config import ProjectResearchConfig
from research_engine.providers.diagnostics import ExecutionDeadlineError, SemanticValidationError
from research_engine.services.acquisition_store import (
    digest,
    persist_batch,
    save_document,
    validate_batch,
)
from research_engine.services.budgets import BudgetExhausted
from research_engine.services.document_text import (
    DocumentProcessingError,
    ProvenanceViolation,
    normalize_text,
)
from research_engine.services.knowledge import passage_present
from research_engine.services.planning_context import bounded_context, knowledge_context
from research_engine.services.reporting import project_snapshot
from research_engine.services.retrieval import SafeRetriever, UnsafeURL, canonical_url
from research_engine.services.search import request_key, request_parameters
from research_engine.services.search_plan import (
    search_contract,
    validate_search_plan,
    validate_search_query,
)
from research_engine.workers.base import WorkerResult

if TYPE_CHECKING:
    from research_engine.workflow.engine import Engine


def validate_narrative_references(
    report: str, evidence: list[Evidence], sources: dict[uuid.UUID, Source]
) -> None:
    evidence_ids = {str(e.id) for e in evidence}
    passage_ids = {str(e.passage_id) for e in evidence if e.passage_id is not None}
    citations = re.findall(r"\[(E|P):([^\]]+)\]", report)
    if any(i not in (evidence_ids if kind == "E" else passage_ids) for kind, i in citations) or (
        evidence and not citations
    ):
        raise ValueError("Synthesis contains unknown or missing registry-bound citations")
    urls = re.findall(r'https?://[^\s\]\)<>"\*]+', report)
    allowed = {s.canonical_url for s in sources.values() if s.id in {e.source_id for e in evidence}}
    if any(canonical_url(url) not in allowed for url in urls):
        raise ValueError("Synthesis cites an unavailable source URL")


@dataclass
class AcquisitionOutcome:
    result: WorkerResult
    complete: bool
    coverage: dict[str, Any]
    technical_failure: bool = False


class EvidenceAcquisition:
    def __init__(
        self, engine: Engine, project_id: uuid.UUID, run_id: uuid.UUID, task_id: uuid.UUID
    ):
        self.engine, self.project_id, self.run_id, self.task_id = (
            engine,
            project_id,
            run_id,
            task_id,
        )
        self.config: AcquisitionConfig = engine.config.acquisition.model_copy(deep=True)
        self.config_hash = engine.config.fingerprint()
        self.started = time.monotonic()
        self.documents: dict[str, FetchReceipt] = {}
        self.queries: dict[str, SearchQuery] = {}
        self.processed: set[str] = set()
        self.requirements: dict[str, str] = {}
        self.inputs: dict[str, Any] = {}
        self.plan: SearchPlan | None = None
        self.round: int = 0
        self.epoch: str | None = None
        self.limit_gaps: list[str] = []
        self.factual_critique: Critique | None = None

    async def checkpoint(self, kind: str, value: dict[str, Any]) -> None:
        raw = json.dumps(
            {
                **value,
                "run_id": str(self.run_id),
                "task_id": str(self.task_id),
                "investigation_epoch": self.epoch,
            },
            ensure_ascii=False,
            sort_keys=True,
            default=str,
        ).encode()
        hash_, location = self.engine.artifacts.put(self.project_id, raw)
        async with self.engine.db.transaction() as s:
            if not await s.scalar(
                select(Artifact.id).where(
                    Artifact.project_id == self.project_id,
                    Artifact.run_id == self.run_id,
                    Artifact.task_id == self.task_id,
                    Artifact.provenance["investigation_epoch"].astext == self.epoch
                    if self.epoch
                    else Artifact.provenance["investigation_epoch"].astext.is_(None),
                    Artifact.kind == kind,
                    Artifact.content_hash == hash_,
                )
            ):
                s.add(
                    Artifact(
                        project_id=self.project_id,
                        run_id=self.run_id,
                        task_id=self.task_id,
                        kind=kind,
                        content_hash=hash_,
                        location=location,
                        provenance={
                            "authoritative_evidence": False,
                            "classification": "processing_manifest",
                            "investigation_epoch": self.epoch,
                        },
                    )
                )

    async def model(
        self,
        key: str,
        role: str,
        schema: Any,
        context: dict[str, Any],
        *,
        validate: Callable[[Any], None] | None = None,
    ) -> Any:
        async with self.engine.db.transaction() as s:
            rows = list(
                await s.scalars(
                    select(AgentExecution).where(
                        AgentExecution.run_id == self.run_id, AgentExecution.task_id == self.task_id
                    )
                )
            )
            from research_engine.services.accounting import cumulative_model_dispatches

            calls = await cumulative_model_dispatches(s, self.run_id, self.task_id)
            existing = next(
                (e for e in rows if e.operation_key.endswith(f"{self.task_id}:acquisition:{key}")),
                None,
            )
            if calls >= self.config.max_model_calls and not (
                existing and existing.status == "completed"
            ):
                raise BudgetExhausted(
                    "Investigation model-call ceiling reached; unprocessed material retained"
                )
        if schema in {SearchPlan, CoverageAssessment}:
            context = {
                **context,
                "search_contract": search_contract(
                    self.config.scope, self.requirements, self.config.queries_per_round
                ),
            }
        if (
            schema is SearchPlan
            and existing
            and existing.status == "failed"
            and existing.output
            and existing.output.get("rejected")
        ):
            rejected = self.engine.artifacts.read(
                self.project_id, existing.output["location"], existing.output["content_hash"]
            )
            try:
                self.validate_plan(SearchPlan.model_validate_json(rejected))
            except SemanticValidationError as error:
                context["previous_validation_failure"] = {
                    "message": str(error),
                    "validation": error.validation_details,
                    "rejected_response_hash": existing.output["content_hash"],
                    "instruction": "Return a newly validated plan using the exact search_contract values; do not repeat the rejected field representations.",
                }
        return await self.engine.agent(
            self.project_id,
            self.run_id,
            self.task_id,
            f"acquisition:{key}",
            role,
            schema,
            context,
            lossless=True,
            validate=validate,
        )

    async def load_inputs(
        self, brief: dict[str, Any], document_paths: list[str], pc: ProjectResearchConfig
    ) -> None:
        async with self.engine.db.transaction() as session:
            task = await session.get(ResearchTask, self.task_id)
            assert task
            self.epoch = task.provenance.get("investigation_epoch")
            key = f"{self.task_id}:acquisition:inputs"
            if self.epoch:
                key = f"epoch:{self.epoch}:" + key
            cached = await session.scalar(
                select(AgentExecution).where(
                    AgentExecution.run_id == self.run_id,
                    AgentExecution.operation_key == key,
                    AgentExecution.status == "completed",
                )
            )
        if cached:
            self.apply_inputs(InvestigationInput.model_validate(cached.output))
            return
        snapshot = await project_snapshot(
            self.engine.db, self.project_id, include_documentation=False
        )
        history = knowledge_context(snapshot, brief["question"])
        await self.checkpoint("acquisition_history", {"context": history})
        planner = self.engine.config.models[self.config.planner_profile]
        historical_budget = max(1000, planner.max_context_chars - len(json.dumps(brief)) - 12000)
        # Historical projections are navigation only; original source passage inputs
        # are never sent through this compressor.
        history = bounded_context(history, historical_budget)
        if pc.acquisition_permissions:
            self.config.permissions = pc.acquisition_permissions
        scope = self.config.scope.model_dump()
        for name, value in pc.acquisition_scope.model_dump().items():
            if value:
                scope[name] = value
        self.config.scope = AcquisitionScope.model_validate(scope)
        document_paths = list(
            dict.fromkeys(
                [*document_paths, *[str(p) for p in self.engine.config.research.document_paths]]
            )
        )
        document_manifests = []
        for location in document_paths:
            path = Path(location)
            if (
                await asyncio.to_thread(path.stat)
            ).st_size <= self.engine.config.research.max_download_bytes:
                raw = await asyncio.to_thread(path.read_bytes)
                document_manifests.append(
                    {"path": location, "hash": digest(raw), "title": path.name}
                )
            else:
                document_manifests.append(
                    {
                        "path": location,
                        "excluded": "Imported document exceeds configured download/parse size",
                    }
                )
        input_value: dict[str, Any] = {
            "brief": brief,
            "scope": scope,
            "documents": document_paths,
            "document_manifests": document_manifests,
            "historical": history,
            "config_hash": self.config_hash,
            "project_config": pc.model_dump(mode="json"),
        }

        async def capture() -> tuple[InvestigationInput, dict[str, Any]]:
            return InvestigationInput(payload=input_value), {
                "provider": "local",
                "usage_complete": True,
                "actual_cost": 0,
            }

        frozen = await self.engine.operation(
            self.project_id,
            self.run_id,
            self.task_id,
            f"{self.task_id}:acquisition:inputs",
            "acquisition_snapshot",
            InvestigationInput,
            capture,
        )
        self.apply_inputs(frozen)

    def apply_inputs(self, frozen: InvestigationInput) -> None:
        self.inputs = dict(frozen.payload)
        pc = ProjectResearchConfig.model_validate(self.inputs["project_config"])
        if pc.acquisition_permissions:
            self.config.permissions = pc.acquisition_permissions
        if (
            self.inputs["config_hash"] != self.config_hash
            and not getattr(self, "compatible_original_hash", None) == self.inputs["config_hash"]
        ):
            raise ValueError("Acquisition recovery requires its original frozen configuration")
        self.config.scope = AcquisitionScope.model_validate(self.inputs["scope"])
        frozen_brief = self.inputs["brief"]
        values = frozen_brief.get("evidence_requirements") or [frozen_brief["completion_criteria"]]
        self.requirements = {f"req-{i + 1}": v for i, v in enumerate(values)}
        self.requirements["completion"] = frozen_brief["completion_criteria"]

    def validate_plan(self, plan: SearchPlan) -> None:
        validate_search_plan(plan, self.config.scope, self.requirements)

    def validate_query(self, q: SearchQuery) -> None:
        validate_search_query(q, self.config.scope, self.requirements)

    async def search(self, q: SearchQuery) -> SearchPage:
        if self.engine.config.research.source == "local":
            raise ValueError(
                "Local research mode does not authorize web search; configure hybrid or web explicitly"
            )
        self.validate_query(q)
        parameters = request_parameters(q, self.config)
        key = request_key(parameters)
        self.queries[key] = q

        async def call() -> tuple[SearchPage, dict[str, Any]]:
            if self.config.search_cache_seconds:
                async with self.engine.db.transaction() as s:
                    cached = await s.scalar(
                        select(AgentExecution)
                        .where(
                            AgentExecution.project_id == self.project_id,
                            AgentExecution.agent == "acquisition_search",
                            AgentExecution.status == "completed",
                            AgentExecution.provenance["cache_key"].astext == key,
                            AgentExecution.created_at
                            >= datetime.now(UTC)
                            - timedelta(seconds=self.config.search_cache_seconds),
                        )
                        .order_by(AgentExecution.created_at.desc())
                    )
                    if cached and cached.output:
                        value = SearchPage.model_validate(cached.output)
                        value.cached_from_execution = str(cached.id)
                        return value, {
                            "provider": "cache",
                            "actual_cost": 0,
                            "usage_complete": True,
                            "cache_key": key,
                            "accounting_components": {},
                        }
            return await self.engine.search_client.search(
                q, self.config, self.engine.config.accounting.search_usd_per_credit
            )

        return await self.engine.operation(
            self.project_id,
            self.run_id,
            self.task_id,
            f"{self.task_id}:acquisition:search:{key}",
            "acquisition_search",
            SearchPage,
            call,
            request={
                "parameters": parameters,
                "query_plan": q.model_dump(),
                "requirement_ids": q.requirement_ids,
                "language": q.language,
                "jurisdiction": q.jurisdiction,
                "config_hash": self.config_hash,
            },
        )

    async def acquire(
        self, url: str, title: str, q: SearchQuery | None = None, local: Path | None = None
    ) -> None:
        try:
            url = canonical_url(url)
        except ValueError:
            pass  # Preserve a rejected raw reference as its own recorded fetch outcome.
        key = digest(url)
        if key in self.documents:
            return
        if len(self.documents) >= self.config.max_fetch_attempts:
            self.limit_gaps.append("Fetch-attempt ceiling left additional candidates unprocessed")
            return
        if sum(r.status == "retrieved" for r in self.documents.values()) >= self.config.max_sources:
            self.limit_gaps.append("Source ceiling left additional candidates unprocessed")
            return

        async def call() -> tuple[FetchReceipt, dict[str, Any]]:
            persisting = False
            acquired_bytes: bytes | None = None
            try:
                if local:
                    if (
                        await asyncio.to_thread(local.stat)
                    ).st_size > self.engine.config.research.max_download_bytes:
                        raise ValueError("Imported source exceeds size limit")
                    raw = await asyncio.to_thread(local.read_bytes)
                    acquired_bytes = raw
                    if url.rsplit("/", 1)[-1] != digest(raw):
                        raise ProvenanceViolation(
                            "Imported document changed since the frozen acquisition input"
                        )
                    persisting = True
                    receipt = await save_document(
                        self.engine,
                        self.project_id,
                        url,
                        title,
                        raw,
                        self.config,
                        origin="imported",
                    )
                else:
                    if self.engine.config.research.source == "local":
                        raise UnsafeURL("Local research mode does not authorize external retrieval")
                    checked = canonical_url(url)
                    self.config.check_access(checked)
                    restrictions = [
                        domains
                        for domains in [
                            self.engine.config.research.allowed_domains,
                            self.config.scope.restricted_domains,
                            q.restricted_domains if q else [],
                        ]
                        if domains
                    ]
                    host = urlsplit(checked).hostname or ""
                    for domains in restrictions:
                        if not any(host == d or host.endswith("." + d) for d in domains):
                            raise UnsafeURL("Source domain is not allowed")
                    retriever = self.engine.acquisition_retriever or SafeRetriever(
                        self.engine.config.research.max_download_bytes,
                        self.engine.config.search.retries,
                        restrictions[-1] if restrictions else [],
                    )
                    # Enforce the intersection before any redirected request, including
                    # compatible parent-domain/subdomain restrictions.
                    if restrictions and isinstance(retriever, SafeRetriever):
                        combined = [
                            d
                            for d in {d for domains in restrictions for d in domains}
                            if all(
                                any(d == other or d.endswith("." + other) for other in domains)
                                for domains in restrictions
                            )
                        ]
                        if not combined:
                            raise UnsafeURL("Domain restriction intersection is empty")
                        retriever.allowed_domains = combined
                    if isinstance(retriever, SafeRetriever):
                        retriever.url_guard = self.config.check_access
                    fetched = await retriever.retrieve_document(checked)
                    acquired_bytes = fetched.content
                    self.config.check_access(fetched.final_url)
                    for domains in restrictions:
                        final_host = urlsplit(fetched.final_url).hostname or ""
                        if not any(
                            final_host == d or final_host.endswith("." + d) for d in domains
                        ):
                            raise UnsafeURL("Redirected source domain is not allowed")
                    persisting = True
                    receipt = await save_document(
                        self.engine,
                        self.project_id,
                        fetched.final_url,
                        title,
                        fetched.content,
                        self.config,
                        provenance={
                            "requested_url": checked,
                            "declared_license_urls": fetched.license_urls,
                            "final_url": fetched.final_url,
                            "redirects": fetched.redirects,
                            "media_type": fetched.media_type,
                            "query_language": q.language if q else None,
                            "query_jurisdiction": q.jurisdiction if q else None,
                        },
                    )
                return receipt, {
                    "provider": "local_retrieval",
                    "usage_complete": True,
                    "actual_cost": 0,
                }
            except DocumentProcessingError as exc:
                return FetchReceipt(
                    status="inaccessible", reason=str(exc), diagnostics=exc.diagnostics
                ), {"provider": "local_retrieval", "usage_complete": True, "actual_cost": 0}
            except DBAPIError as exc:
                # A rolled-back content encoding rejection is source-local. Connections,
                # disk, transaction and integrity failures must still stop recovery.
                if getattr(exc.orig, "sqlstate", None) != "22021":
                    raise
                return FetchReceipt(
                    status="inaccessible",
                    reason="Document text rejected by PostgreSQL (SQLSTATE 22021)",
                    raw_content_hash=digest(acquired_bytes) if acquired_bytes is not None else None,
                    diagnostics={
                        "stage": "persistence",
                        "error_type": type(exc).__name__,
                        "sqlstate": "22021",
                    },
                ), {"provider": "local_retrieval", "usage_complete": True, "actual_cost": 0}
            except (ValueError, OSError) as exc:
                if (
                    persisting
                    or isinstance(exc, ProvenanceViolation)
                    or (local and isinstance(exc, OSError))
                ):
                    raise  # Do not demote provenance/storage failures to retrieval outcomes.
                return FetchReceipt(
                    status="rejected" if isinstance(exc, ValueError) else "inaccessible",
                    reason=normalize_text(str(exc)[:1000])[0],
                    diagnostics={"stage": "retrieval", "error_type": type(exc).__name__},
                ), {"provider": "local_retrieval", "usage_complete": True, "actual_cost": 0}
            except (httpx.HTTPError, TimeoutError) as exc:
                return FetchReceipt(status="inaccessible", reason=type(exc).__name__), {
                    "provider": "local_retrieval",
                    "usage_complete": True,
                    "actual_cost": 0,
                }

        receipt = await self.engine.operation(
            self.project_id,
            self.run_id,
            self.task_id,
            f"{self.task_id}:acquisition:fetch:{key}",
            "acquisition_fetch",
            FetchReceipt,
            call,
            request={"url": url, "config_hash": self.config_hash},
        )
        if receipt.status == "retrieved":
            async with self.engine.db.transaction() as session:
                document = await session.get(
                    AcquisitionDocument, uuid.UUID(receipt.document_id or "")
                )
                if (
                    not document
                    or document.project_id != self.project_id
                    or document.raw_content_hash != receipt.raw_content_hash
                    or str(document.source_id) != receipt.source_id
                ):
                    raise ValueError("Cached acquisition document failed provenance validation")
                if document.original_document_id:
                    original = await session.get(SourceDocument, document.original_document_id)
                    assert original
                    self.engine.documents.read(
                        self.project_id, original.location, original.content_hash
                    )
        self.documents[key] = receipt
        await self.checkpoint(
            "acquisition_registry",
            {"documents": {k: v.model_dump() for k, v in self.documents.items()}},
        )

    async def extract(self) -> dict[str, Any] | None:
        ids = [uuid.UUID(i) for r in self.documents.values() for i in r.passage_ids]
        async with self.engine.db.transaction() as s:
            passages = list(
                await s.scalars(
                    select(SourcePassage)
                    .where(SourcePassage.project_id == self.project_id, SourcePassage.id.in_(ids))
                    .order_by(SourcePassage.acquisition_document_id, SourcePassage.start_offset)
                )
            )
            sources = {
                source.id: source
                for source in await s.scalars(
                    select(Source).where(Source.project_id == self.project_id)
                )
            }
        available = [p for p in passages if p.text is not None]
        available.sort(
            key=lambda p: (
                p.provenance.get("origin") == "imported",
                str(p.acquisition_document_id),
                p.start_offset,
            )
        )
        if any(p.text is not None and digest(p.text) != p.content_hash for p in passages):
            raise ValueError("Retained passage failed its immutable content hash")
        for i in range(0, len(available), 1):
            if i >= self.config.max_passages:
                break
            # Build whole-passage batches bounded by serialized size; never clip text.
            if str(available[i].id) in self.processed:
                continue
            batch: list[dict[str, Any]] = []
            size = 0
            for p in available[i:]:
                if str(p.id) in self.processed:
                    continue
                row = {
                    "source_id": str(p.source_id),
                    "document_id": str(p.acquisition_document_id),
                    "passage_id": str(p.id),
                    "text": p.text,
                    "locator": p.locator,
                    "source": {
                        "url": sources[p.source_id].canonical_url,
                        "title": sources[p.source_id].title,
                        "published_at": sources[p.source_id].published_at,
                        **sources[p.source_id].provenance,
                    },
                }
                chars = len(json.dumps(row, ensure_ascii=False))
                if batch and size + chars > self.config.batch_chars:
                    break
                if len(self.processed) + len(batch) >= self.config.max_passages:
                    break
                if chars > self.config.batch_chars:
                    raise ValueError(
                        "One complete source passage exceeds the extraction batch limit"
                    )
                batch.append(row)
                size += chars
            if not batch:
                break
            key = digest(json.dumps([r["passage_id"] for r in batch]))
            allowed = {
                str(p.id): p for p in passages if str(p.id) in {r["passage_id"] for r in batch}
            }
            extraction = await self.model(
                f"extract:{key}",
                "acquisition_extractor",
                SourceExtraction,
                {
                    "trusted_brief": self.inputs["brief"],
                    "requirements": self.requirements,
                    "passages": batch,
                },
                validate=partial(
                    validate_batch, allowed=allowed, requirements=set(self.requirements)
                ),
            )
            allowed = {
                str(p.id): p for p in passages if str(p.id) in {r["passage_id"] for r in batch}
            }
            await persist_batch(
                self.engine,
                self.project_id,
                self.run_id,
                self.task_id,
                extraction,
                allowed,
                set(self.requirements),
            )
            self.processed.update(extraction.processed_passage_ids)
            await self.checkpoint(
                "acquisition_processing",
                {
                    "processed_passage_ids": sorted(self.processed),
                    "all_passage_ids": [str(p.id) for p in passages],
                },
            )

        return None

    async def restore(self) -> None:
        """Replay receipts into knowledge idempotently, without repeating successful I/O."""
        async with self.engine.db.transaction() as session:
            operations = list(
                await session.scalars(
                    select(AgentExecution)
                    .where(
                        AgentExecution.run_id == self.run_id,
                        AgentExecution.task_id == self.task_id,
                        AgentExecution.status == "completed",
                    )
                    .order_by(AgentExecution.created_at)
                )
            )
            rounds = list(
                await session.scalars(
                    select(Artifact).where(
                        Artifact.run_id == self.run_id,
                        Artifact.task_id == self.task_id,
                        Artifact.kind == "acquisition_round",
                    )
                )
            )
        prefix = f"epoch:{self.epoch}:" if self.epoch else f"{self.task_id}:"
        operations = [o for o in operations if o.operation_key.startswith(prefix)]
        rounds = [a for a in rounds if a.provenance.get("investigation_epoch") == self.epoch]
        for artifact in rounds:
            payload = json.loads(
                self.engine.artifacts.read(
                    self.project_id, artifact.location, artifact.content_hash
                )
            )
            self.round = max(self.round, int(payload["round"]))
        for operation in operations:
            if operation.agent != "acquisition_search":
                continue
            request_artifact = operation.provenance.get("request_artifact")
            if not request_artifact:
                raise ValueError("Search recovery requires its original request artifact")
            request = json.loads(
                self.engine.artifacts.read(
                    self.project_id, request_artifact["location"], request_artifact["content_hash"]
                )
            )
            query = SearchQuery.model_validate(request["query_plan"])
            self.validate_query(query)
            key = request_key(request_parameters(query, self.config))
            self.queries[key] = query
            page = SearchPage.model_validate(operation.output)
            for result in page.results:
                await self.acquire(result.url, result.title, query)
        for operation in operations:
            if operation.agent != "acquisition_extractor":
                continue
            if ":extract-v2:" in operation.operation_key:
                continue  # The versioned controller restores its own processing receipts.
            extraction = SourceExtraction.model_validate(operation.output)
            ids = [uuid.UUID(i) for i in extraction.processed_passage_ids]
            async with self.engine.db.transaction() as session:
                passages = list(
                    await session.scalars(
                        select(SourcePassage).where(
                            SourcePassage.project_id == self.project_id, SourcePassage.id.in_(ids)
                        )
                    )
                )
            if len(passages) != len(set(ids)):
                raise ValueError("Extraction recovery references unavailable original passages")
            await persist_batch(
                self.engine,
                self.project_id,
                self.run_id,
                self.task_id,
                extraction,
                {str(p.id): p for p in passages},
                set(self.requirements),
            )
            self.processed.update(extraction.processed_passage_ids)

    async def verify(self) -> dict[str, Any] | None:
        async with self.engine.db.transaction() as s:
            claims = list(
                await s.scalars(
                    select(Claim)
                    .where(Claim.project_id == self.project_id, Claim.task_id == self.task_id)
                    .order_by(Claim.id)
                )
            )
            evidence = list(
                await s.scalars(
                    select(Evidence)
                    .where(
                        Evidence.claim_id.in_([c.id for c in claims]),
                        Evidence.passage_id.is_not(None),
                    )
                    .order_by(Evidence.id)
                )
            )
            passages = {
                p.id: p
                for p in await s.scalars(
                    select(SourcePassage).where(
                        SourcePassage.id.in_([e.passage_id for e in evidence])
                    )
                )
            }
            sources = {
                source.id: source
                for source in await s.scalars(
                    select(Source).where(Source.project_id == self.project_id)
                )
            }
        by_id = {c.id: c for c in claims}
        for e in evidence:
            assert e.passage_id is not None
            p = passages[e.passage_id]
            c = by_id[e.claim_id]
            source = sources[e.source_id]
            if p.text is None or digest(p.text) != p.content_hash:
                raise ValueError("Original passage integrity check failed before verification")
            if c.kind != "direct" or source.provenance.get("origin") == "imported":
                async with self.engine.db.transaction() as s:
                    row = await s.get(Evidence, e.id)
                    assert row
                    row.verification_status = "unsupported"
                    row.provenance = {
                        **row.provenance,
                        "verification_processing": "completed",
                        "verification": {
                            "verified": False,
                            "rationale": "Nonempirical claim or imported background cannot independently corroborate an empirical fact",
                        },
                    }
                continue
            checks = []
            for n in range(self.engine.config.workflow.verification_passes):
                role = (
                    "verifier_secondary"
                    if n and "verifier_secondary" in self.engine.config.agents
                    else "verifier"
                )
                check = await self.model(
                    f"verify:{e.id}:{n}",
                    role,
                    PassageVerification,
                    {
                        "trusted_brief": self.inputs["brief"],
                        "claim": {
                            "id": str(c.id),
                            "text": c.text,
                            "kind": c.kind,
                            "jurisdiction": c.jurisdiction,
                            "time_period": c.time_period,
                            "units": c.units,
                            "denominator": c.provenance.get("denominator"),
                        },
                        "source_id": str(source.id),
                        "document_id": str(p.acquisition_document_id),
                        "passage_id": str(p.id),
                        "source": {
                            "url": source.canonical_url,
                            "published_at": source.published_at,
                            **source.provenance,
                        },
                        "excerpt": e.excerpt,
                        "stance": e.stance,
                        "original": p.text,
                    },
                )
                checks.append(check.model_dump())
            verified = (
                c.kind == "direct"
                and source.provenance.get("origin") != "imported"
                and source.provenance.get("authority") in {"primary", "unknown"}
                and p.text is not None
                and passage_present(e.excerpt, p.text)
                and all(
                    all(
                        v[k]
                        for k in [
                            "supported",
                            "jurisdiction_matches",
                            "scope_matches",
                            "time_matches",
                            "original_source",
                        ]
                    )
                    for v in checks
                )
            )
            async with self.engine.db.transaction() as s:
                row = await s.get(Evidence, e.id)
                assert row
                row.verification_status = "verified" if verified else "unsupported"
                row.provenance = {
                    **row.provenance,
                    "verification_processing": "completed",
                    "verification": {"verified": verified, "passes": checks},
                }
        async with self.engine.db.transaction() as s:
            for claim in claims:
                rows = list(await s.scalars(select(Evidence).where(Evidence.claim_id == claim.id)))
                supporting = any(
                    e.verification_status == "verified" and e.stance == "supporting" for e in rows
                )
                opposing = any(
                    e.verification_status == "verified" and e.stance == "opposing" for e in rows
                )
                current = await s.get(Claim, claim.id)
                assert current
                current.status = (
                    "disputed" if opposing else "supported" if supporting else "unsupported"
                )
                for finding in await s.scalars(select(Finding).where(Finding.claim_id == claim.id)):
                    finding.status = current.status

        return None

    async def assess(self, pc: ProjectResearchConfig) -> dict[str, Any]:
        async with self.engine.db.transaction() as s:
            claims = list(
                await s.scalars(
                    select(Claim)
                    .where(Claim.task_id == self.task_id, Claim.project_id == self.project_id)
                    .order_by(Claim.id)
                )
            )
            es = list(
                await s.scalars(
                    select(Evidence)
                    .where(Evidence.claim_id.in_([c.id for c in claims]))
                    .order_by(Evidence.id)
                )
            )
            sources = {
                src.id: src
                for src in await s.scalars(
                    select(Source).where(Source.project_id == self.project_id)
                )
            }
        if self.engine.config.workflow.research_only:
            critique_context = {
                "trusted_brief": self.inputs["brief"],
                "requirements": self.requirements,
                "claims": [
                    {
                        "id": str(c.id),
                        "text": c.text,
                        "status": c.status,
                        "kind": c.kind,
                        "jurisdiction": c.jurisdiction,
                        "time_period": c.time_period,
                        "requirement_ids": c.provenance.get("requirement_ids", []),
                    }
                    for c in claims
                ],
                "evidence": [
                    {
                        "id": str(e.id),
                        "claim_id": str(e.claim_id),
                        "stance": e.stance,
                        "status": e.verification_status,
                        "excerpt": e.excerpt,
                        "source_id": str(e.source_id),
                        "passage_id": str(e.passage_id),
                        "source_url": sources[e.source_id].canonical_url,
                        "published_at": sources[e.source_id].published_at,
                        "effective_at": sources[e.source_id].effective_at,
                        "authority": sources[e.source_id].provenance.get("authority"),
                        "independence_group": sources[e.source_id].provenance.get(
                            "independence_group"
                        ),
                    }
                    for e in es
                ],
            }
            self.factual_critique = await self.model(
                "factual-critic:" + digest(json.dumps(critique_context, sort_keys=True)),
                "critic",
                Critique,
                critique_context,
            )
        gaps = list(self.limit_gaps)
        if self.factual_critique:
            gaps.extend("Factual criticism: " + g.text for g in self.factual_critique.gaps)
            gaps.extend(
                "Reported factual conflict requiring investigation: " + text
                for text in self.factual_critique.contradictions
            )
            if self.factual_critique.critical_blocker:
                gaps.append("Factual critical blocker: " + self.factual_critique.rationale)

        assessments = []
        followups = []
        human = []
        justified = False
        for key, text in self.requirements.items():
            relevant = {c.id: c for c in claims if key in c.provenance.get("requirement_ids", [])}
            evidence = [e for e in es if e.claim_id in relevant]
            coverage_context = {
                "trusted_brief": self.inputs["brief"],
                "factual_critique": self.factual_critique.model_dump()
                if self.factual_critique
                else None,
                "requirements": {key: text},
                "claims": [
                    {
                        "id": str(c.id),
                        "text": c.text,
                        "kind": c.kind,
                        "status": c.status,
                        "jurisdiction": c.jurisdiction,
                        "time_period": c.time_period,
                        "units": c.units,
                        "denominator": c.provenance.get("denominator"),
                    }
                    for c in relevant.values()
                ],
                "evidence": [
                    {
                        "id": str(e.id),
                        "source_id": str(e.source_id),
                        "passage_id": str(e.passage_id),
                        "status": e.verification_status,
                        "stance": e.stance,
                        "claim": relevant[e.claim_id].text,
                        "jurisdiction": relevant[e.claim_id].jurisdiction,
                        "independence_group": sources[e.source_id].provenance.get(
                            "independence_group"
                        ),
                    }
                    for e in evidence
                ],
                "acquisition_queries": [q.model_dump() for q in self.queries.values()],
                "processing": {
                    "processed_passages": len(self.processed),
                    "total_passages": sum(len(r.passage_ids) for r in self.documents.values()),
                    "limitations": [x for r in self.documents.values() for x in r.limitations],
                },
            }
            valid = {str(e.id): e for e in evidence if e.verification_status == "verified"}

            def validate_coverage(
                value: CoverageAssessment,
                key: str = key,
                valid_ids: frozenset[str] = frozenset(valid),
                all_ids: frozenset[str] = frozenset(str(e.id) for e in evidence),
            ) -> None:
                if len(value.requirements) != 1 or value.requirements[0].requirement_id != key:
                    raise ValueError("Coverage assessment omitted or invented a requirement")
                requirement = value.requirements[0]
                permitted = valid_ids if requirement.satisfied else all_ids
                if not set(requirement.evidence_ids) <= permitted:
                    raise ValueError("Coverage cites unknown or ineligible evidence")
                for query in value.followup_queries:
                    self.validate_query(query)

            model = await self.model(
                f"coverage:{key}:{digest(json.dumps(coverage_context, sort_keys=True))}",
                "acquisition_coverage",
                CoverageAssessment,
                coverage_context,
                validate=validate_coverage,
            )
            if len(model.requirements) != 1 or model.requirements[0].requirement_id != key:
                raise ValueError("Coverage assessment omitted or invented a requirement")
            a = model.requirements[0]
            valid = {str(e.id): e for e in evidence if e.verification_status == "verified"}
            used = [valid[i] for i in a.evidence_ids if i in valid]
            independent = {
                sources[e.source_id].provenance.get(
                    "independence_group", sources[e.source_id].canonical_url
                )
                for e in used
                if e.stance == "supporting"
                and sources[e.source_id].provenance.get("independence_group")
            }
            if a.satisfied and len(independent) < pc.evidence_policy.min_independent_sources:
                a.satisfied = False
            if not a.satisfied:
                gaps.append(
                    f"{key}: {a.rationale}; independent supporting originals={len(independent)}"
                )
            for q in model.followup_queries:
                self.validate_query(q)
            assessments.append(a.model_dump())
            gaps.extend(model.gaps)
            followups.extend(model.followup_queries)
            human.extend(model.human_questions)
            if a.human_investigation_required:
                human.append(f"{key}: {a.rationale}")
            justified |= model.additional_research_justified
        expected_languages = set(
            self.config.scope.languages or (self.plan.languages if self.plan else [])
        )
        expected_jurisdictions = set(
            self.config.scope.jurisdictions or (self.plan.jurisdictions if self.plan else [])
        )
        async with self.engine.db.transaction() as session:
            processed_rows = list(
                await session.scalars(
                    select(SourcePassage).where(
                        SourcePassage.project_id == self.project_id,
                        SourcePassage.id.in_([uuid.UUID(i) for i in self.processed]),
                    )
                )
            )
        source_languages = {
            language
            for p in processed_rows
            if p.provenance.get("origin") != "imported"
            for language in p.provenance.get("processing_assessment", {}).get("languages", [])
        }
        if self.config.require_language_coverage and expected_languages - {
            q.language for q in self.queries.values()
        }:
            gaps.append("Insufficient required language search coverage")
        if self.config.require_language_coverage and expected_languages - source_languages:
            gaps.append("Insufficient required original-source language coverage")
        if self.config.require_jurisdiction_coverage and expected_jurisdictions - {
            q.jurisdiction for q in self.queries.values()
        }:
            gaps.append("Insufficient required jurisdiction search coverage")
        verified_jurisdictions = {
            c.jurisdiction for c in claims if c.status in {"supported", "disputed"}
        }
        if (
            self.config.require_jurisdiction_coverage
            and expected_jurisdictions - verified_jurisdictions
        ):
            gaps.append("Insufficient verified jurisdiction evidence coverage")
        if pc.evidence_policy.investigate_disconfirmation and self.config.require_disconfirmation:
            for key in self.requirements:
                if not any(
                    q.intent == "disconfirm" and key in q.requirement_ids
                    for q in self.queries.values()
                ):
                    gaps.append(f"{key}: alternative explanations/opposing evidence not searched")
        unprocessed = sum(len(r.passage_ids) for r in self.documents.values()) - len(self.processed)
        if unprocessed:
            gaps.append(f"Material unprocessed/withheld passages: {unprocessed}")
        for receipt in self.documents.values():
            gaps.extend(receipt.limitations)
        if any(c.kind == "direct" and c.status == "unsupported" for c in claims):
            gaps.append("Unsupported factual claims remain")
        if self.factual_critique and self.factual_critique.needs_human:
            human.append(self.factual_critique.rationale)
        value = {
            "complete": not gaps and all(a["satisfied"] for a in assessments) and not human,
            "round": self.round,
            "requirements": assessments,
            "gaps": sorted(set(gaps)),
            "human_questions": sorted(set(human)),
            "followup_queries": [q.model_dump() for q in followups],
            "additional_research_justified": justified,
            "processed_passage_ids": sorted(self.processed),
            "unprocessed_passages": unprocessed,
            "queries": [q.model_dump() for q in self.queries.values()],
        }
        await self.checkpoint("acquisition_coverage", value)
        return value

    async def synthesis(self, coverage: dict[str, Any]) -> str:
        async with self.engine.db.transaction() as s:
            run = await s.get(ResearchRun, self.run_id)
            assert run
            writer_instruction = run.provenance.get("prompts", {}).get("acquisition_writer", "")
            claims = list(
                await s.scalars(
                    select(Claim)
                    .where(Claim.task_id == self.task_id, Claim.project_id == self.project_id)
                    .order_by(Claim.id)
                )
            )
            es = list(
                await s.scalars(
                    select(Evidence)
                    .where(Evidence.claim_id.in_([c.id for c in claims]))
                    .order_by(Evidence.id)
                )
            )
            sources = {
                src.id: src
                for src in await s.scalars(
                    select(Source).where(Source.project_id == self.project_id)
                )
            }
        bundle = {
            "trusted_brief": {
                **self.inputs["brief"],
                "writer_instruction": writer_instruction
                + (
                    "\nFactual research only. No commercial attractiveness evaluation, business recommendations or strategic decisions. Respect supplied quotation and redistribution flags; paraphrase factual findings where quotations are unavailable."
                    if self.engine.config.workflow.research_only
                    else ""
                ),
            },
            "coverage": coverage,
            "findings": [
                {
                    "claim_id": str(c.id),
                    "text": c.text,
                    "kind": c.kind,
                    "status": c.status,
                    "jurisdiction": c.jurisdiction,
                    "time_period": c.time_period,
                    "units": c.units,
                    "denominator": c.provenance.get("denominator"),
                }
                for c in claims
            ],
            "evidence": [
                {
                    "id": str(e.id),
                    "claim_id": str(e.claim_id),
                    "source_id": str(e.source_id),
                    "document_id": e.provenance.get("acquisition_document_id"),
                    "passage_id": str(e.passage_id),
                    "excerpt": e.excerpt
                    if (sources[e.source_id].provenance.get("source_permission") or {}).get(
                        "quotation", True
                    )
                    else None,
                    "quotation_allowed": (
                        sources[e.source_id].provenance.get("source_permission") or {}
                    ).get("quotation", True),
                    "source_permission": sources[e.source_id].provenance.get("source_permission"),
                    "status": e.verification_status,
                    "stance": e.stance,
                    "source_url": sources[e.source_id].canonical_url,
                }
                for e in es
            ],
        }

        async def write() -> tuple[ResearchNarrative, dict[str, Any]]:
            if self.engine.evidence_writer is None:
                from research_engine.workers.evidence_writer import GPTResearcherWriter

                writer = GPTResearcherWriter(
                    self.engine.config,
                    checkpoint_dir=self.engine.artifacts.root
                    / str(self.project_id)
                    / "writer-checkpoints"
                    / str(self.task_id),
                )
            else:
                writer = self.engine.evidence_writer
            async with self.engine.db.transaction() as session:
                current = await session.get(ResearchRun, self.run_id)
                assert current
                remaining = (
                    self.engine.config.limits.max_seconds
                    - await self.engine._active_elapsed(current)
                )
            async with asyncio.timeout(max(0, remaining)):
                result = await writer.write(bundle)
            return ResearchNarrative(report=result.report), {
                **result.usage,
                "provider": result.provider,
                "model": result.model,
                "estimated_cost": result.estimated_cost,
                "actual_cost": result.actual_cost,
                "effective_settings": result.usage.get(
                    "effective_settings",
                    self.engine.config.models[
                        self.engine.config.acquisition.writer_profile
                    ].model_dump(),
                ),
            }

        narrative = await self.engine.operation(
            self.project_id,
            self.run_id,
            self.task_id,
            f"{self.task_id}:acquisition:writer:{digest(json.dumps(bundle, sort_keys=True))}",
            "acquisition_writer",
            ResearchNarrative,
            write,
            request={"bundle": bundle, "config_hash": self.config_hash},
            validate=lambda value: validate_narrative_references(value.report, es, sources),
        )
        validate_narrative_references(narrative.report, es, sources)
        register_lines = []
        for e in es:
            source = sources[e.source_id]
            permission = source.provenance.get("source_permission") or {}
            register_lines.append(
                f"- [E:{e.id}] source `{e.source_id}`, document `{e.provenance.get('acquisition_document_id')}`, passage `{e.passage_id}`, {e.verification_status}: [{source.title or source.canonical_url}]({source.canonical_url}). Attribution: {permission.get('attribution') or source.title or source.canonical_url}. Rights: {permission.get('permission_basis', 'Historical source policy')}. Quotation: {permission.get('quotation', True)}; redistribution: {permission.get('redistribution', False)}. Licence/terms: {', '.join(permission.get('license_urls', []) + permission.get('terms_urls', []))}. Report transformations: extraction, segmentation and factual synthesis; no source endorsement."
            )
        register = "\n\n## Persistent evidence register\n\n" + "\n".join(register_lines)

        status = "COMPLETE EVIDENCE COVERAGE" if coverage["complete"] else "PARTIAL INVESTIGATION"
        return f"# {status}\n\n" + narrative.report + register

    async def run(
        self, brief: dict[str, Any], document_paths: list[str], pc: ProjectResearchConfig
    ) -> AcquisitionOutcome:
        coverage: dict[str, Any] = {
            "complete": False,
            "gaps": ["Acquisition not started"],
            "unprocessed_passages": 0,
        }
        report = ""
        technical = False
        try:
            await self.load_inputs(brief, document_paths, pc)
            await self.restore()
            self.plan = await self.model(
                "plan",
                "acquisition_planner",
                SearchPlan,
                {
                    **self.inputs,
                    "requirements": self.requirements,
                    "query_limit": self.config.queries_per_round,
                },
                validate=self.validate_plan,
            )
            self.validate_plan(self.plan)
            for document in self.inputs["document_manifests"]:
                if document.get("excluded"):
                    self.limit_gaps.append(document["excluded"])
                    continue
                await self.acquire(
                    "https://documents.invalid/" + document["hash"],
                    document["title"],
                    local=Path(document["path"]),
                )
            for url in list(
                dict.fromkeys(
                    [
                        *self.engine.config.research.source_urls,
                        *self.config.scope.known_original_urls,
                        *self.plan.known_original_urls,
                    ]
                )
            ):
                await self.acquire(url, url)
            next_queries = self.plan.queries
            for round_index in range(self.round, self.config.max_rounds):
                self.round = round_index
                await self.checkpoint(
                    "acquisition_round", {"round": self.round, "config_hash": self.config_hash}
                )
                executed = 0
                for q in next_queries:
                    self.validate_query(q)
                    key = request_key(request_parameters(q, self.config))
                    if key in self.queries:
                        continue
                    if (
                        len(self.queries) >= self.config.max_queries
                        or executed >= self.config.queries_per_round
                    ):
                        break
                    page = await self.search(q)
                    executed += 1
                    for result in page.results:
                        await self.acquire(result.url, result.title, q)
                await self.extract()
                await self.verify()
                coverage = await self.assess(pc)
                if (
                    coverage["complete"]
                    or not coverage["additional_research_justified"]
                    or coverage["human_questions"]
                ):
                    break
                next_queries = [SearchQuery.model_validate(q) for q in coverage["followup_queries"]]
                if not any(
                    request_key(request_parameters(q, self.config)) not in self.queries
                    for q in next_queries
                ):
                    coverage["gaps"].append(
                        "No new justified nonduplicate searches; coverage remains partial"
                    )
                    break
            if not coverage["complete"] and self.round + 1 >= self.config.max_rounds:
                coverage["gaps"].append("Acquisition round ceiling reached")
            report = await self.synthesis(coverage)
        except Exception as exc:
            from research_engine.providers.openai import ProviderFailure

            technical = not isinstance(exc, (BudgetExhausted, ExecutionDeadlineError))
            reason = (
                str(exc)
                if isinstance(exc, (BudgetExhausted, ExecutionDeadlineError, ValueError))
                and not isinstance(exc, ProviderFailure)
                else type(exc).__name__
            )
            coverage = {
                **coverage,
                "complete": False,
                "gaps": [*coverage.get("gaps", []), f"Processing stopped: {reason}"],
                "failure_type": type(exc).__name__,
                "failure_stage": getattr(exc, "failure_diagnostics", {}).get("stage"),
                "technical_failure": technical,
                "unprocessed_passages": max(
                    0,
                    sum(len(r.passage_ids) for r in self.documents.values()) - len(self.processed),
                ),
            }
        await self.checkpoint(
            "acquisition_outcome",
            {"coverage": coverage, "report": report, "config_hash": self.config_hash},
        )
        return AcquisitionOutcome(
            WorkerResult(
                report=report,
                status="completed" if coverage["complete"] else "partial",
                diagnostics={
                    "stage": coverage.get("failure_stage") or "evidence_first",
                    "coverage": coverage,
                    "factual_critique": self.factual_critique.model_dump()
                    if self.factual_critique
                    else None,
                },
                provider="evidence-first",
                usage={
                    "usage_complete": True,
                    "worker_total_cost_complete": True,
                    "accounted_in_stage_receipts": True,
                },
            ),
            coverage["complete"],
            coverage,
            technical,
        )
