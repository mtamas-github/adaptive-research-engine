"""Canonical evidence-first acquisition: one controller for fresh runs and resume.

Provider dispatch, repair and accounting belong to Engine. Retained evidence and
question answers use explicit functions; historical runtimes are never selected.
"""

from __future__ import annotations

import asyncio
import json
import math
import re
import unicodedata
import uuid
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import httpx
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError

from research_engine.acquisition_config import AcquisitionConfig, AcquisitionScope
from research_engine.agents.acquisition import (
    FetchReceipt,
    InvestigationInput,
    SearchPage,
    SearchQuery,
    SearchResult,
)
from research_engine.config import Configuration
from research_engine.contracts import ResearchResult
from research_engine.db.models import (
    AcquisitionDocument,
    AgentExecution,
    Artifact,
    ResearchRun,
    ResearchTask,
    Source,
    SourceDocument,
    SourcePassage,
)
from research_engine.project_config import ProjectResearchConfig
from research_engine.providers.diagnostics import ApplicationContextError, ExecutionDeadlineError
from research_engine.providers.openai import ProviderFailure
from research_engine.services import answers, evidence
from research_engine.services.accounting import research_task_ids
from research_engine.services.acquisition_store import digest, save_document
from research_engine.services.budgets import BudgetExhausted
from research_engine.services.document_text import (
    DocumentProcessingError,
    ProvenanceViolation,
    normalize_text,
)
from research_engine.services.evidence import output_failure
from research_engine.services.planning_context import bounded_context, knowledge_context
from research_engine.services.reporting import project_snapshot
from research_engine.services.retrieval import SafeRetriever, UnsafeURL, canonical_url
from research_engine.services.search import request_key, request_parameters
from research_engine.services.search_plan import validate_search_query
from research_engine.services.source_authority import document_authority

PROTOCOL = "canonical-v1"

if TYPE_CHECKING:
    from research_engine.workflow.engine import Engine


@dataclass
class AcquisitionOutcome:
    result: ResearchResult
    complete: bool
    coverage: dict[str, Any]
    technical_failure: bool = False


def _normal(value: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", value).casefold()))


def deduplicate_gaps(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge observations, never their evidence verdicts or qualification scope."""
    groups: list[dict[str, Any]] = []
    for row in rows:
        text = str(row.get("text") or row.get("question") or "").strip()
        if not text:
            continue
        scope = (row.get("requirement_id"), row.get("jurisdiction"), bool(row.get("human_only")))
        tokens = set(_normal(text).split())
        match = None
        for group in groups:
            if scope != group["_scope"]:
                continue
            other = group["_tokens"]
            similarity = len(tokens & other) / max(1, len(tokens | other))
            same_key = row.get("key") and row.get("key") == group["key"]
            if same_key or similarity >= 0.72:
                match = group
                break
        if match is None:
            match = {
                **row,
                "text": text,
                "key": row.get("key") or digest(json.dumps([scope, _normal(text)])),
                "observations": [],
                "provisional": True,
                "_scope": scope,
                "_tokens": tokens,
            }
            groups.append(match)
        observation = {k: v for k, v in row.items() if k != "observations"}
        for item in [observation, *row.get("observations", [])]:
            if item not in match["observations"]:
                match["observations"].append(item)
    return [{k: v for k, v in g.items() if not k.startswith("_")} for g in groups]


def answers_improved(before: dict[str, Any], after: dict[str, Any]) -> bool:
    prior_obligations = {item["key"]: item for item in before.get("methodology_obligations", [])}
    if any(
        item.get("satisfied") and not prior_obligations.get(item["key"], {}).get("satisfied")
        for item in after.get("methodology_obligations", [])
    ):
        return True
    previous = {r["requirement_id"]: r for r in before.get("requirements", [])}
    rank = {"unresolved": 0, "partial": 1, "supported": 2}
    for row in after.get("requirements", []):
        old = previous.get(row["requirement_id"], {})
        if rank.get(row.get("state", "unresolved"), 0) > rank.get(
            old.get("state", "unresolved"), 0
        ):
            return True
        support = set(row.get("supporting_evidence_ids", row.get("evidence_ids", [])))
        prior_support = set(old.get("supporting_evidence_ids", old.get("evidence_ids", [])))
        if support - prior_support and row.get("provisional_answer") != old.get(
            "provisional_answer"
        ):
            return True
        gaps = {g.get("key") for g in row.get("gaps", [])}
        prior_gaps = {g.get("key") for g in old.get("gaps", [])}
        if prior_gaps and gaps < prior_gaps:
            return True
    return False


def order_queries(
    queries: list[SearchQuery], uses: list[SearchQuery], assessments: dict[str, dict[str, Any]]
) -> list[SearchQuery]:
    """Give uncovered questions a first turn before more searches for the same question."""
    counts = Counter(k for q in uses for k in set(q.requirement_ids))
    ordered = []
    pending = list(queries)
    while pending:

        def priority(q: SearchQuery) -> tuple[int, int, int]:
            return min(
                (
                    counts[k],
                    len(assessments.get(k, {}).get("supporting_evidence_ids", [])),
                    int(assessments.get(k, {}).get("state") == "partial"),
                )
                for k in q.requirement_ids
            )

        chosen = min(pending, key=priority)
        ordered.append(chosen)
        counts.update(set(chosen.requirement_ids))
        pending.remove(chosen)
    return ordered


def query_work_key(query: SearchQuery, gaps: list[dict[str, Any]]) -> str:
    """Duplicate observations cannot schedule the same normalized scoped query.

    A broad shared gap alone must not collapse materially different questions,
    original domains, languages or jurisdictions into a single search.
    """
    return digest(
        json.dumps(
            [
                sorted(query.requirement_ids),
                query.language,
                query.jurisdiction,
                query.intent,
                query.source_type,
                sorted(query.restricted_domains),
                sorted(query.preferred_domains),
                _normal(query.query),
            ],
            ensure_ascii=False,
        )
    )


async def load_question_state(controller: Any) -> dict[str, Any]:
    async with controller.engine.db.transaction() as session:
        rows = list(
            await session.scalars(
                select(Artifact)
                .where(
                    Artifact.run_id == controller.run_id,
                    Artifact.task_id == controller.task_id,
                    Artifact.kind == "acquisition_question_state",
                )
                .order_by(Artifact.created_at.desc(), Artifact.id.desc())
            )
        )
    for row in rows:
        data = json.loads(
            controller.engine.artifacts.read(controller.project_id, row.location, row.content_hash)
        )
        if data.get("investigation_epoch") == controller.epoch:
            return dict(data)
    return {
        "round": controller.round,
        "attempted_work": [],
        "completed_queries": [],
        "deferred_stages": [],
        "gap_leads": [],
        "coverage": {},
    }


async def _approved_leads(controller: Any) -> list[dict[str, Any]]:
    async with controller.engine.db.transaction() as session:
        run = await session.get(ResearchRun, controller.run_id)
        return (
            list((run.provenance.get("question_orchestration") or {}).get("gap_leads", []))
            if run
            else []
        )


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
        self.config = engine.config.acquisition.model_copy(deep=True)
        self.config_hash = engine.config.fingerprint()
        self.documents: dict[str, FetchReceipt] = {}
        self.search_results: dict[str, tuple[SearchQuery, SearchResult]] = {}
        self.search_pages: dict[str, tuple[str, SearchPage]] = {}
        self.queries: dict[str, SearchQuery] = {}
        self.search_uses: dict[str, list[SearchQuery]] = {}
        self.processed: set[str] = set()
        self.requirements: dict[str, str] = {}
        self.inputs: dict[str, Any] = {}
        self.round = 0
        self.epoch: str | None = None
        self.limit_gaps: list[str] = []
        self.continuation: dict[str, Any] = {}
        self.knowledge_task_ids: set[uuid.UUID] = {task_id}
        self.report_operation_key: str | None = None
        self.factual_synthesis: dict[str, Any] | None = None

    async def model(
        self,
        key: str,
        role: str,
        schema: Any,
        context: dict[str, Any],
        *,
        validate: Callable[[Any], None] | None = None,
        repair_context: Callable[[Any, dict[str, Any], int], dict[str, Any] | None] | None = None,
    ) -> Any:
        context = dict(context)
        context.setdefault(
            "_coverage_required_calls",
            0
            if role == "acquisition_writer"
            else len(self.requirements) - bool(answers.completion_components(self)),
        )
        if role == "acquisition_writer":
            context.setdefault("_coverage_phase", "final")
            if report_key := getattr(self, "report_operation_key", None):
                context["_report_operation_key"] = report_key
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
            repair_context=repair_context,
        )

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
            if kind == "acquisition_outcome" and "report" not in value:
                task = await s.get(ResearchTask, self.task_id)
                if task is None or task.project_id != self.project_id:
                    raise ProvenanceViolation("Outcome task is outside this project")
                task.provenance = {**task.provenance, "acquisition_coverage": value["coverage"]}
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

    async def load_inputs(
        self, brief: dict[str, Any], document_paths: list[str], pc: ProjectResearchConfig
    ) -> None:
        async with self.engine.db.transaction() as session:
            task = await session.get(ResearchTask, self.task_id)
            assert task
            self.epoch = task.provenance.get("investigation_epoch")
            self.continuation = dict(task.provenance.get("research_continuation") or {})
            self.knowledge_task_ids = await research_task_ids(session, self.run_id, self.task_id)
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
        profile = self.engine.config.models[self.config.coverage_profile]
        historical_budget = max(1000, profile.max_context_chars - len(json.dumps(brief)) - 12000)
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
            "controller_protocol": PROTOCOL,
            "source_policy": self.source_policy(),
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
        if self.inputs.get("controller_protocol") != PROTOCOL:
            raise ValueError("Historical acquisition snapshots require explicit legacy tooling")
        if self.inputs["config_hash"] != self.config_hash:
            raise ValueError("Resume requires the unchanged frozen canonical configuration")
        self.config.scope = AcquisitionScope.model_validate(self.inputs["scope"])
        frozen_brief = self.inputs["brief"]
        values = frozen_brief.get("evidence_requirements") or [frozen_brief["completion_criteria"]]
        self.requirements = {f"req-{i + 1}": v for i, v in enumerate(values)}
        self.requirements["completion"] = frozen_brief["completion_criteria"]
        # This is a derived planning view; the frozen policy/artifact stays intact.
        self.inputs["source_policy"] = self.source_policy()
        self.validate_source_scope()

    def validate_query(self, q: SearchQuery) -> None:
        validate_search_query(q, self.config.scope, self.requirements)
        if (
            q.intent == "original"
            and q.restricted_domains
            and all(not self._domain_can_process(d) for d in q.restricted_domains)
        ):
            raise PermissionError(
                "Original-source query is restricted entirely to domains whose reviewed policy forbids processing; choose permitted originals or record a human-only gap"
            )

    def permitted_followups(self, queries: list[SearchQuery]) -> list[SearchQuery]:
        """Intersect suggestions with trusted search scope; never widen a restricted query."""
        permitted = []
        scope = self.config.scope.restricted_domains
        for query in queries:
            domains = query.restricted_domains or list(scope)
            if scope:
                domains = list(
                    dict.fromkeys(
                        d if d == cap or d.endswith("." + cap) else cap
                        for d in domains
                        for cap in scope
                        if d == cap or d.endswith("." + cap) or cap.endswith("." + d)
                    )
                )
                if not domains:
                    continue
            allowed = [d for d in domains if self._domain_can_process(d)]
            if domains and not allowed:
                continue
            permitted.append(query.model_copy(update={"restricted_domains": allowed}))
        return permitted

    def ranked_results(self, query: SearchQuery, results: list[SearchResult]) -> list[SearchResult]:
        # Specific product identifiers and uncommon subject terms discriminate
        # between originals better than generic catalogue/navigation vocabulary.
        def terms(value: str) -> set[str]:
            return set(re.findall(r"[^\W_]+(?:[.\-][^\W_]+)*", value.casefold())) - {
                "the",
                "and",
                "for",
                "from",
                "with",
                "or",
                "of",
                "to",
                "a",
                "in",
            }

        subject = terms(" ".join(self.requirements[k] for k in query.requirement_ids))
        search = terms(re.sub(r"\bsite:\S+", "", query.query, flags=re.I))
        titles = [terms(r.title) for r in results]
        snippets = [terms(r.content) for r in results]
        frequency = Counter(
            t for title, snippet in zip(titles, snippets, strict=True) for t in title | snippet
        )
        weights = {
            t: math.log1p((len(results) + 1) / (frequency[t] + 1))
            * (int(t in subject) + int(t in search))
            for t in subject | search
        }
        scores = [
            sum(weights.get(t, 0) for t in sorted(title)) * 3
            + sum(weights.get(t, 0) for t in sorted(snippet))
            for title, snippet in zip(titles, snippets, strict=True)
        ]
        return [
            results[i]
            for i in sorted(
                range(len(results)), key=lambda i: (scores[i], results[i].score or 0), reverse=True
            )
        ]

    async def source_capacity(self) -> int:
        if len(self.documents) >= self.config.max_fetch_attempts:
            raise BudgetExhausted("Fetch-attempt ceiling reached")
        if len(self.processed) >= self.config.max_passages:
            raise BudgetExhausted("No remaining passage-processing capacity")
        remaining = self.config.max_sources - len(await self.usable_sources())
        if remaining <= 0:
            raise BudgetExhausted("Usable external-source ceiling reached")
        return remaining

    def _domain_can_process(self, domain: str) -> bool:
        # Search eligibility is existential, not a grant for the entire host.
        # Resolve every candidate through the same full-URL resolver as retrieval.
        domain = domain.lower().rstrip(".")
        candidates = {"https://" + domain + "/"}
        candidates.update(
            u
            for u in self.config.scope.known_original_urls
            if (urlsplit(u).hostname or "") == domain
            or (urlsplit(u).hostname or "").endswith("." + domain)
        )
        for permission in self.config.permissions:
            if permission.domain == "*":
                continue
            if domain == permission.domain or domain.endswith("." + permission.domain):
                host = domain
            elif permission.domain.endswith("." + domain):
                host = permission.domain
            else:
                continue
            candidates.update("https://" + host + path for path in permission.path_prefixes)
        for url in candidates:
            rule = self.config.permission_for(url)
            if rule is None or (
                rule.review_status == "trusted"
                and rule.access
                and rule.processing
                and (rule.passages or rule.full_document)
            ):
                return True
        return False

    def validate_source_scope(self) -> None:
        domains = self.config.scope.restricted_domains
        if domains and not any(self._domain_can_process(d) for d in domains):
            raise PermissionError(
                "Source-policy configuration leaves no processable original path in the "
                "mandatory search domains: " + ", ".join(domains)
            )

    def source_policy(self) -> dict[str, Any]:
        rows = [
            {
                k: p.model_dump(mode="json")[k]
                for k in (
                    "domain",
                    "access",
                    "processing",
                    "passages",
                    "full_document",
                    "review_status",
                    "permission_basis",
                    "path_prefixes",
                    "license_urls",
                    "excluded_path_prefixes",
                    "excluded_url_substrings",
                    "quotation",
                    "redistribution",
                )
            }
            for p in self.config.permissions
        ]
        return {
            "rules": rows,
            "usable_original_domains": sorted(
                {
                    p.domain
                    for p in self.config.permissions
                    if p.domain != "*"
                    and p.review_status == "trusted"
                    and p.access
                    and p.processing
                    and (p.passages or p.full_document)
                    and self._domain_can_process(p.domain)
                }
            ),
            "conditional_license_urls": sorted(
                {u for p in self.config.permissions if p.domain == "*" for u in p.license_urls}
            ),
            "metadata_only_domains": [
                p.domain
                for p in self.config.permissions
                if p.access
                and not p.processing
                and not p.path_prefixes
                and not self._domain_can_process(p.domain)
            ],
            "access_denied_domains": [
                p.domain
                for p in self.config.permissions
                if not p.access and not p.path_prefixes and not self._domain_can_process(p.domain)
            ],
            "instruction": "Prioritise originals with established processing and passage rights. A usable domain may have only specific permitted paths: apply the most specific rule to each full URL; a default denial does not override an explicit allowed path or permit unrelated paths. Metadata-only domains cannot supply retained evidence. Discovery is not restricted to reviewed domains; unknown publishers remain leads until a reviewed licence basis applies. Do not infer reuse rights from public access or bypass restricted channels.",
        }

    def _effective_search(self, q: SearchQuery) -> tuple[SearchQuery, AcquisitionConfig]:
        q = q.model_copy(
            update={
                "preferred_domains": [d for d in q.preferred_domains if self._domain_can_process(d)]
            }
        )
        effective = self.config.model_copy(deep=True)
        effective.scope.preferred_domains = [
            d for d in effective.scope.preferred_domains if self._domain_can_process(d)
        ]
        return q, effective

    def search_key(self, q: SearchQuery) -> str:
        effective_query, effective = self._effective_search(q)
        return request_key(request_parameters(effective_query, effective))

    async def search(self, q: SearchQuery) -> SearchPage:
        if self.continuation.get("retained_only"):
            raise PermissionError(
                "This continuation authorizes retained evidence only; search is not authorized"
            )
        if self.engine.config.research.source == "local":
            raise ValueError(
                "Local research mode does not authorize web search; configure hybrid or web explicitly"
            )
        self.validate_query(q)
        proposed = q.model_dump(mode="json")
        q, effective = self._effective_search(q)
        parameters = request_parameters(q, effective)
        key = request_key(parameters)
        operation_key = f"{self.task_id}:acquisition:search:{key}"
        request = {
            "parameters": parameters,
            "query_plan": q.model_dump(),
            "requirement_ids": q.requirement_ids,
            "language": q.language,
            "jurisdiction": q.jurisdiction,
            "config_hash": self.config_hash,
            "proposed_query_plan": proposed,
            "coverage_required_calls": len(self.requirements)
            - bool(answers.completion_components(self)),
            "controller_protocol": PROTOCOL,
        }
        async with self.engine.db.transaction() as session:
            previous = await session.scalar(
                select(AgentExecution).where(
                    AgentExecution.run_id == self.run_id,
                    AgentExecution.operation_key == operation_key,
                )
            )
        if previous:
            ref = previous.provenance.get("request_artifact")
            if not ref:
                raise ProvenanceViolation("Cached search has no immutable paid request")
            saved = json.loads(
                self.engine.artifacts.read(self.project_id, ref["location"], ref["content_hash"])
            )
            if (
                saved.get("controller_protocol") != PROTOCOL
                or saved.get("config_hash") != self.config_hash
                or request_key(saved["parameters"]) != key
            ):
                raise ProvenanceViolation(
                    "Cached search is incompatible with this frozen physical request"
                )
            request = saved  # Purpose metadata never rewrites a paid operation's identity.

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
            await self.source_capacity()
            return await self.engine.search_client.search(
                q, effective, self.engine.config.accounting.search_usd_per_credit
            )

        if key in self.search_pages:
            operation_key, page = self.search_pages[key]
        else:
            page = await self.engine.operation(
                self.project_id,
                self.run_id,
                self.task_id,
                operation_key,
                "acquisition_search",
                SearchPage,
                call,
                request=request,
            )
            self.search_pages[key] = (operation_key, page)
        self.queries.setdefault(key, q)
        uses = self.search_uses.setdefault(key, [])
        if q not in uses:
            uses.append(q)
        await self.checkpoint(
            "acquisition_search_use",
            {
                "cache_key": key,
                "query_plan": q.model_dump(mode="json"),
                "proposed_query_plan": proposed,
                "paid_operation_key": operation_key,
                "cache_reused": bool(previous and previous.status == "completed")
                or operation_key != f"{self.task_id}:acquisition:search:{key}",
                "controller_protocol": PROTOCOL,
                "config_hash": self.config_hash,
            },
        )
        return page

    async def restore(self) -> None:
        """Load this protocol's receipts only; resume never initiates retrieval."""
        async with self.engine.db.transaction() as session:
            # Export restores frozen inputs directly rather than calling
            # load_inputs. Bind the same validated lineage for every restore.
            task = await session.get(ResearchTask, self.task_id)
            if task is None or task.project_id != self.project_id:
                raise ProvenanceViolation("Research task is outside this project")
            self.continuation = dict(task.provenance.get("research_continuation") or {})
            self.knowledge_task_ids = await research_task_ids(session, self.run_id, self.task_id)
            operations = list(
                await session.scalars(
                    select(AgentExecution)
                    .where(
                        AgentExecution.run_id == self.run_id,
                        AgentExecution.task_id.in_(self.knowledge_task_ids),
                        AgentExecution.status == "completed",
                    )
                    .order_by(AgentExecution.created_at)
                )
            )
            rounds = list(
                await session.scalars(
                    select(Artifact).where(
                        Artifact.run_id == self.run_id,
                        Artifact.task_id.in_(self.knowledge_task_ids),
                        Artifact.kind.in_(["acquisition_round", "acquisition_search_use"]),
                    )
                )
            )
            run = await session.get(ResearchRun, self.run_id)
        hashes = {self.task_id: self.config_hash}
        epochs = {self.task_id: self.epoch}
        for snapshot in operations:
            assert snapshot.task_id is not None
            if snapshot.task_id == self.task_id or snapshot.agent != "acquisition_snapshot":
                continue
            frozen = InvestigationInput.model_validate(snapshot.output).payload
            if any(
                frozen.get(key) != self.inputs.get(key)
                for key in ("brief", "scope", "project_config", "source_policy")
            ):
                raise ProvenanceViolation(
                    "Continuation changes the original research or source policy"
                )
            prior_hash = str(frozen["config_hash"])
            settings = next(
                (
                    revision["source_settings"]
                    for revision in (run.provenance.get("resource_revisions", []) if run else [])
                    if revision.get("source_config_hash") == prior_hash
                ),
                None,
            )
            if settings is None:
                raise ProvenanceViolation(
                    "Continuation requires the audited original configuration"
                )
            original = Configuration.model_validate(settings)
            if original.fingerprint() != prior_hash:
                raise ProvenanceViolation(
                    "Original continuation configuration failed its immutable hash"
                )
            old, current = (
                original.model_dump(mode="json"),
                self.engine.config.model_dump(mode="json"),
            )
            # Active processing duration is an explicitly reviewed resource
            # ceiling; provider/model timeout and all evidence policies stay fixed.
            old["research"].pop("timeout", None)
            current["research"].pop("timeout", None)
            for key in ("models", "agents", "workflow", "research", "search", "accounting"):
                if old[key] != current[key]:
                    raise ProvenanceViolation(
                        "Continuation changes operational configuration: " + key
                    )
            for value in (old["acquisition"], current["acquisition"]):
                value.pop("max_model_calls", None)
                value.pop("max_sources", None)
                if value.get("question_driven"):
                    for stage in value["question_driven"].get("stages", {}).values():
                        stage.pop("max_model_calls", None)
            if old["acquisition"] != current["acquisition"]:
                raise ProvenanceViolation(
                    "Continuation changes acquisition policy rather than resource capacity"
                )
            hashes[snapshot.task_id] = prior_hash
            epochs[snapshot.task_id] = snapshot.provenance.get("investigation_epoch")
        if set(hashes) != self.knowledge_task_ids:
            raise ProvenanceViolation(
                "Continuation is missing an ancestor's completed input snapshot"
            )
        prefix = f"epoch:{self.epoch}:{self.task_id}:" if self.epoch else f"{self.task_id}:"
        for artifact in rounds:
            assert artifact.task_id is not None
            data = json.loads(
                self.engine.artifacts.read(
                    self.project_id, artifact.location, artifact.content_hash
                )
            )
            if data.get("investigation_epoch") == epochs.get(artifact.task_id):
                if artifact.kind == "acquisition_round":
                    self.round = max(self.round, int(data["round"]))
        for operation in operations:
            assert operation.task_id is not None
            epoch = epochs[operation.task_id]
            prefix = f"epoch:{epoch}:{operation.task_id}:" if epoch else f"{operation.task_id}:"
            if not operation.operation_key.startswith(prefix) or operation.agent not in {
                "acquisition_search",
                "acquisition_fetch",
            }:
                continue
            reference = operation.provenance.get("request_artifact")
            if not reference:
                raise ProvenanceViolation("Acquisition receipt has no immutable request")
            request = json.loads(
                self.engine.artifacts.read(
                    self.project_id, reference["location"], reference["content_hash"]
                )
            )
            if (
                request.get("controller_protocol") != PROTOCOL
                or request.get("config_hash") != hashes[operation.task_id]
            ):
                raise ProvenanceViolation(
                    "Acquisition receipt is outside this frozen canonical protocol"
                )
            if operation.agent == "acquisition_search":
                query = SearchQuery.model_validate(request["query_plan"])
                self.validate_query(query)
                page = SearchPage.model_validate(operation.output)
                self.search_pages[request_key(request["parameters"])] = (
                    operation.operation_key,
                    page,
                )
                for result in page.results:
                    self.search_results.setdefault(result.url, (query, result))
                self.queries[request_key(request["parameters"])] = query
                self.search_uses.setdefault(request_key(request["parameters"]), []).append(query)
            else:
                receipt = FetchReceipt.model_validate(operation.output)
                try:
                    url = canonical_url(request["url"])
                except ValueError:
                    if receipt.status != "rejected":
                        raise ProvenanceViolation(
                            "Invalid URL in a nonrejected acquisition receipt"
                        ) from None
                    url = request["url"]
                self.documents[digest(url)] = receipt
                if receipt.status == "retrieved":
                    async with self.engine.db.transaction() as session:
                        document = await session.get(
                            AcquisitionDocument, uuid.UUID(receipt.document_id or "")
                        )
                        source = await session.get(Source, uuid.UUID(receipt.source_id or ""))
                        # A later direct request can reuse the exact original
                        # already acquired through a validated redirect. Only
                        # recorded request/final/redirect URLs are aliases.
                        recorded_urls = (
                            {
                                canonical_url(value)
                                for value in [
                                    document.provenance.get("requested_url", source.canonical_url),
                                    document.provenance.get("final_url", source.canonical_url),
                                    *document.provenance.get("redirects", []),
                                ]
                            }
                            if document and source
                            else set()
                        )
                        if (
                            not document
                            or not source
                            or document.project_id != self.project_id
                            or source.project_id != self.project_id
                            or document.source_id != source.id
                            or document.raw_content_hash != receipt.raw_content_hash
                            or canonical_url(
                                document.provenance.get("final_url", source.canonical_url)
                            )
                            != source.canonical_url
                        ):
                            raise ProvenanceViolation(
                                "Restored source receipt failed document identity validation"
                            )
                        chain = receipt.diagnostics.get("redirect_chain")
                        if chain is None and url not in recorded_urls:
                            # Older deduplicated fetches kept the last redirect trace on the
                            # source. Only use it for its own fetch interval and exact version.
                            trace = source.provenance
                            if (
                                source.content_hash == document.raw_content_hash
                                and source.retrieved_at is not None
                                and operation.created_at
                                <= source.retrieved_at
                                <= operation.updated_at
                                and trace.get("requested_url") == url
                                and trace.get("redirects")
                            ):
                                chain = [*trace["redirects"], trace.get("final_url")]
                        if chain is not None:
                            if (
                                operation.project_id != self.project_id
                                or operation.operation_key
                                != f"{prefix}acquisition:fetch:{digest(url)}"
                                or not isinstance(chain, list)
                                or len(chain) < 2
                                or chain[0] != url
                                or chain[-1] != source.canonical_url
                            ):
                                raise ProvenanceViolation(
                                    "Redirect chain does not bind this fetch to its document version"
                                )
                            for hop in chain:
                                self.config.check_access(canonical_url(hop))
                        elif url not in recorded_urls:
                            raise ProvenanceViolation(
                                "Restored source receipt failed document identity validation"
                            )
                        if document.original_document_id:
                            original_document = await session.get(
                                SourceDocument, document.original_document_id
                            )
                            if (
                                not original_document
                                or original_document.content_hash != document.raw_content_hash
                            ):
                                raise ProvenanceViolation("Retained source document is missing")
                            self.engine.documents.read(
                                self.project_id,
                                original_document.location,
                                original_document.content_hash,
                            )
                        permission = self.config.permission_for(
                            source.canonical_url,
                            document.provenance.get("declared_license_urls", []),
                        )
                        if (
                            permission
                            and (
                                permission.review_status != "trusted"
                                or not permission.access
                                or not permission.processing
                                or not (permission.passages or permission.full_document)
                            )
                            and receipt.passage_ids
                        ):
                            raise ProvenanceViolation(
                                "Restored receipt is outside current retained-source permissions"
                            )
        for artifact in rounds:
            assert artifact.task_id is not None
            if artifact.kind != "acquisition_search_use":
                continue
            data = json.loads(
                self.engine.artifacts.read(
                    self.project_id, artifact.location, artifact.content_hash
                )
            )
            if data.get("investigation_epoch") != epochs.get(artifact.task_id):
                continue
            if (
                data.get("controller_protocol") != PROTOCOL
                or data.get("config_hash") != hashes[artifact.task_id]
                or data["cache_key"] not in self.queries
            ):
                raise ProvenanceViolation(
                    "Search-use checkpoint is not bound to a completed canonical search"
                )
            query = SearchQuery.model_validate(data["query_plan"])
            self.validate_query(query)
            uses = self.search_uses.setdefault(data["cache_key"], [])
            if query not in uses:
                uses.append(query)

    async def usable_sources(self, receipts: Iterable[FetchReceipt] | None = None) -> set[str]:
        """Count available permitted external originals, never transport labels."""
        candidates = list(self.documents.values() if receipts is None else receipts)
        ids = {uuid.UUID(r.document_id) for r in candidates if r.document_id and r.passage_ids}
        if not ids:
            return set()
        async with self.engine.db.transaction() as session:
            docs = list(
                await session.scalars(
                    select(AcquisitionDocument).where(
                        AcquisitionDocument.project_id == self.project_id,
                        AcquisitionDocument.id.in_(ids),
                    )
                )
            )
            passages = list(
                await session.scalars(
                    select(SourcePassage).where(
                        SourcePassage.project_id == self.project_id,
                        SourcePassage.acquisition_document_id.in_(ids),
                    )
                )
            )
            sources = {
                s.id: s
                for s in await session.scalars(
                    select(Source).where(Source.project_id == self.project_id)
                )
            }
        if {d.id for d in docs} != ids:
            raise ProvenanceViolation("Acquisition registry references missing document versions")
        usable = set()
        for document in docs:
            rows = [p for p in passages if p.acquisition_document_id == document.id]
            if any(p.text is not None and digest(p.text) != p.content_hash for p in rows):
                raise ProvenanceViolation("Retained source passage failed its immutable hash")
            permission = document.provenance.get("permission") or {}
            if document.provenance.get("origin") == "imported" or not any(p.text for p in rows):
                continue
            if not (
                permission.get("review_status") == "trusted"
                and permission.get("access")
                and permission.get("processing")
                and (permission.get("passages") or permission.get("full_document"))
            ):
                continue
            source = sources[document.source_id]
            if not document_authority(source, document, rows)["policy_scope_review_required"]:
                usable.add(str(document.id))
        return usable

    async def retained_query_documents(
        self, query: SearchQuery
    ) -> tuple[set[str], set[str]] | None:
        """Reuse an explicitly requested retained original, never claim a new search.

        Contrary/new-source discovery remains external work. This only recognizes
        a request to read specific original URLs, not arbitrary semantic similarity.
        """
        if query.intent not in {"original", "support"} or not re.match(
            r"^(?:independently\s+)?(?:retrieve|review|verify|fetch|read|acquire)\b",
            query.query,
            re.I,
        ):
            return None
        if re.search(
            r"\b(?:other|additional|new|alternative|independent)\s+(?:sources?|documents?|originals?)\b",
            query.query,
            re.I,
        ):
            return None
        raw_urls = re.findall(r"https?://[^\s<>\"']+", query.query, re.I)
        if not raw_urls:
            return None
        try:
            urls = {canonical_url(u.rstrip(".,;:!?)]}")) for u in raw_urls}
            for url in urls:
                self.config.check_access(url)
        except ValueError:
            return None
        receipts = {
            key: receipt
            for key, receipt in self.documents.items()
            if receipt.status == "retrieved" and receipt.document_id and receipt.passage_ids
        }
        usable = await self.usable_sources(receipts.values())
        if not usable:
            return None
        async with self.engine.db.transaction() as session:
            sources = {
                str(source.id): source.canonical_url
                for source in await session.scalars(
                    select(Source).where(
                        Source.project_id == self.project_id,
                        Source.id.in_(
                            [uuid.UUID(r.source_id) for r in receipts.values() if r.source_id]
                        ),
                    )
                )
            }
            available = [
                p
                for p in await session.scalars(
                    select(SourcePassage).where(
                        SourcePassage.project_id == self.project_id,
                        SourcePassage.acquisition_document_id.in_([uuid.UUID(i) for i in usable]),
                    )
                )
                if p.text is not None and not p.provenance.get("policy_scope_hold")
            ]
            usable &= {str(p.acquisition_document_id) for p in available}
            documents: set[str] = set()
            for url in urls:
                matches = {
                    r.document_id
                    for key, r in receipts.items()
                    if r.document_id in usable
                    and (key == digest(url) or sources.get(r.source_id or "") == url)
                }
                if not matches:
                    return None
                documents.update(identifier for identifier in matches if identifier)
            pending = {
                str(p.id)
                for p in available
                if str(p.acquisition_document_id) in documents and str(p.id) not in self.processed
            }
        return documents, pending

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
        if self.continuation.get("retained_only"):
            raise PermissionError(
                "This continuation authorizes retained evidence only; retrieval is not authorized"
            )
        if len(self.documents) >= self.config.max_fetch_attempts:
            self.limit_gaps.append("Fetch-attempt ceiling left additional candidates unprocessed")
            return
        if local is None and len(await self.usable_sources()) >= self.config.max_sources:
            self.limit_gaps.append(
                "Usable external-source ceiling left additional candidates unprocessed"
            )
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
                    if fetched.redirects:
                        receipt.diagnostics["redirect_chain"] = [
                            *fetched.redirects,
                            fetched.final_url,
                        ]
                if receipt.status == "retrieved" and not receipt.passage_ids:
                    receipt = receipt.model_copy(
                        update={
                            "status": "inaccessible",
                            "reason": "; ".join(receipt.limitations)
                            or "No retained original text passages are available",
                            "diagnostics": {
                                **receipt.diagnostics,
                                "stage": "source_processing",
                                "usable_evidence": False,
                            },
                        }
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
            request={"url": url, "config_hash": self.config_hash, "controller_protocol": PROTOCOL},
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
            {
                "documents": {k: v.model_dump() for k, v in self.documents.items()},
                "fetch_attempts": len(self.documents),
                "usable_external_sources": len(await self.usable_sources()),
            },
        )

    async def run(
        self, brief: dict[str, Any], document_paths: list[str], pc: ProjectResearchConfig
    ) -> AcquisitionOutcome:
        c = self
        state: dict[str, Any] = {}
        coverage: dict[str, Any] = {
            "complete": False,
            "requirements": [],
            "gaps": [],
            "stop_reason": "processing_incomplete",
        }
        technical = False
        report_allowed = False
        report = ""
        acquisition_limited = False

        async def defer(stage: str, error: Exception) -> None:
            nonlocal acquisition_limited
            acquisition_limited |= stage == "acquisition"
            state.setdefault("deferred_stages", []).append(
                {"stage": stage, "error_type": type(error).__name__, "reason": str(error)}
            )
            await c.checkpoint("acquisition_question_state", state)

        try:
            await c.load_inputs(brief, document_paths, pc)
            await c.restore()
            report_allowed = True
            for document in c.inputs["document_manifests"]:
                if document.get("excluded"):
                    c.limit_gaps.append(document["excluded"])
                else:
                    from pathlib import Path

                    await c.acquire(
                        "https://documents.invalid/" + document["hash"],
                        document["title"],
                        local=Path(document["path"]),
                    )
            await evidence.restore_processing(c)
            state = await load_question_state(c)
            if c.continuation and not state.get("continuation_prepared"):
                rows, _ = await evidence._load_passages(c)
                selected_passages = set(c.continuation["passage_ids"])
                context_ids = set(c.continuation.get("context_passage_ids", []))
                readable = {
                    str(p.id): p
                    for p in rows
                    if p.text is not None and not p.provenance.get("policy_scope_hold")
                }
                if (
                    (not selected_passages and not c.continuation.get("lead_urls"))
                    or selected_passages & context_ids
                    or not (selected_passages | context_ids) <= readable.keys()
                ):
                    raise ProvenanceViolation(
                        "Continuation selection contains missing, held, withheld or overlapping main/context passages"
                    )
                if selected_passages:
                    state.setdefault("pending_processing", []).insert(
                        0,
                        {
                            "document_ids": sorted(
                                {
                                    str(readable[i].acquisition_document_id)
                                    for i in selected_passages
                                }
                            ),
                            "passage_ids": sorted(selected_passages),
                            "context_passage_ids": sorted(context_ids),
                            "requirement_ids": list(c.requirements),
                            "focus_text": " ".join(c.requirements.values()),
                            "provided_known": True,
                        },
                    )
                leads = c.continuation.get("lead_urls", [])
                if leads and (
                    c.continuation.get("retained_only") or set(leads) - c.search_results.keys()
                ):
                    raise ProvenanceViolation(
                        "Continuation lead is outside the recorded discovery receipts"
                    )
                # Crash recovery may already have fetched part of this selection.
                lead_frontiers: dict[tuple[str, ...], set[str]] = {}
                for url in leads:
                    query, result = c.search_results[url]
                    key = digest(canonical_url(url))
                    if key not in c.documents:
                        try:
                            await c.source_capacity()
                            await c.acquire(url, result.title, query)
                        except (BudgetExhausted, ExecutionDeadlineError) as error:
                            await defer("acquisition", error)
                            break
                    receipt = c.documents.get(key)
                    if (
                        receipt
                        and receipt.document_id in await c.usable_sources([receipt])
                        and receipt.document_id
                    ):
                        lead_frontiers.setdefault(tuple(query.requirement_ids), set()).add(
                            receipt.document_id
                        )
                for ids, docs in lead_frontiers.items():
                    state.setdefault("pending_processing", []).append(
                        {
                            "document_ids": sorted(docs),
                            "requirement_ids": list(ids),
                            "focus_text": " ".join(c.requirements[k] for k in ids),
                            "provided_known": True,
                        }
                    )
                state["known_sources_prepared"] = True
                state["continuation_prepared"] = True
            active = state.pop("active_processing", None)
            if active and active not in state.setdefault("pending_processing", []):
                state["pending_processing"].append(active)
            approved_leads = await _approved_leads(c)
            state["gap_leads"] = deduplicate_gaps([*state.get("gap_leads", []), *approved_leads])
            c.round = max(c.round, int(state.get("round", 0)))
            cached = state.get("coverage", {})
            cached_answers = {
                item["requirement_id"]: item for item in cached.get("requirements", [])
            }
            criterion_ids = set(c.requirements) - (
                {"completion"} if answers.completion_components(c) else set()
            )
            if (
                cached.get("complete")
                or cached.get("criteria_satisfied")
                or (
                    criterion_ids
                    and criterion_ids <= cached_answers.keys()
                    and all(cached_answers[key].get("satisfied") for key in criterion_ids)
                )
            ):
                # A checkpoint is not an exemption from current evidence checks.
                # Unchanged support reuses its assessment without another model;
                # invalidated support or new material opposition is reassessed.
                state["coverage"] = await answers.assess_questions(
                    c, pc, gap_leads=approved_leads, phase="progress"
                )
                if any(
                    item.get("methodology_required") for item in state.get("pending_processing", [])
                ):
                    # A search receipt does not finish processing its returned
                    # originals after a crash between acquisition and extraction.
                    state["coverage"]["complete"] = False
                    state["coverage"]["stop_reason"] = "processing_incomplete"
            if not state.get("coverage", {}).get("complete") and not state.get(
                "known_sources_prepared"
            ):
                known = list(
                    dict.fromkeys(
                        [
                            *c.engine.config.research.source_urls,
                            *c.config.scope.known_original_urls,
                        ]
                    )
                )
                known_documents: set[str] = set()
                prepared = True
                for url in known:
                    try:
                        await c.acquire(url, url)
                    except (BudgetExhausted, ExecutionDeadlineError) as error:
                        prepared = False
                        await defer("acquisition", error)
                        break
                    try:
                        key = digest(canonical_url(url))
                    except ValueError:
                        key = digest(url)
                    receipt = c.documents.get(key)
                    if receipt and receipt.document_id and receipt.passage_ids:
                        known_documents.add(receipt.document_id)
                if known_documents:
                    state.setdefault("pending_processing", []).insert(
                        0,
                        {
                            "document_ids": sorted(known_documents),
                            "requirement_ids": list(c.requirements),
                            "focus_text": " ".join(c.requirements.values()),
                            "provided_known": True,
                        },
                    )
                state["known_sources_prepared"] = prepared
                await c.checkpoint("acquisition_question_state", state)

            # Approved originals are actionable input, not a reason for repeated
            # empty-evidence assessments. Process their retained passages first.
            pending = state.get("pending_processing", [])
            if pending or state.get("coverage", {}).get("complete"):
                coverage = state.get("coverage") or coverage
            elif c.processed:
                coverage = await answers.assess_questions(
                    c, pc, gap_leads=approved_leads, phase="progress"
                )
            elif state.get("coverage"):
                coverage = state["coverage"]
            else:
                coverage = await answers.assess_questions(
                    c, pc, gap_leads=approved_leads, phase="initial", max_requests=1
                )
            state["coverage"] = coverage
            state["gap_leads"] = deduplicate_gaps(
                [*state["gap_leads"], *coverage.get("question_gaps", [])]
            )
            await c.checkpoint("acquisition_question_state", state)

            # Imported backgrounds remain available, but are processed only if a
            # selected question requires them; they never establish original support.
            attempted = set(state.get("attempted_work", []))
            stalled_frontiers: set[tuple[str, ...]] = set()
            while not coverage.get("complete"):
                prior_coverage = coverage
                assessments = {
                    item["requirement_id"]: item for item in coverage.get("requirements", [])
                }
                unresolved = {
                    key for key in c.requirements if not assessments.get(key, {}).get("satisfied")
                }
                if coverage.get("criteria_satisfied"):
                    unresolved.clear()
                proposed = [
                    SearchQuery.model_validate(q) for q in coverage.get("followup_queries", [])
                ]
                proposed.extend(
                    SearchQuery.model_validate(item["query"])
                    for item in state.get("queued_queries", [])
                    if item["work_key"] not in attempted
                )
                needed = {
                    r["requirement_id"]
                    for r in coverage.get("requirements", [])
                    if not r.get("satisfied") and r.get("additional_research_justified")
                }
                uses = [q for group in c.search_uses.values() for q in group]
                material = []
                mandatory_query_keys: set[str] = set()
                for query in proposed:
                    mandatory = (
                        (
                            c.config.require_disconfirmation
                            and pc.evidence_policy.investigate_disconfirmation
                            and query.intent == "disconfirm"
                            and any(
                                not any(
                                    old.intent == "disconfirm" and key in old.requirement_ids
                                    for old in uses
                                )
                                for key in query.requirement_ids
                            )
                        )
                        or (
                            query.language in pc.methodology.required_search_languages
                            and query.language not in {old.language for old in uses}
                        )
                        or (
                            c.config.require_jurisdiction_coverage
                            and query.jurisdiction not in {old.jurisdiction for old in uses}
                        )
                    )
                    if needed.intersection(query.requirement_ids) or mandatory:
                        material.append(query)
                        if mandatory:
                            mandatory_query_keys.add(query_work_key(query, state["gap_leads"]))
                    else:
                        item = {
                            "query": query.model_dump(mode="json"),
                            "reason": "Reassessment found no remaining material or mandatory coverage need",
                        }
                        if item not in state.setdefault("deferred_queries", []):
                            state["deferred_queries"].append(item)
                proposed = material
                proposed = order_queries(proposed, uses, assessments)
                selected: list[tuple[str, SearchQuery]] = []
                for query in proposed:
                    if c.continuation.get("retained_only"):
                        item = {
                            "query": query.model_dump(mode="json"),
                            "reason": "Only the approved retained passage selection is authorized; no further search or retrieval",
                        }
                        if item not in state.setdefault("deferred_queries", []):
                            state["deferred_queries"].append(item)
                        continue
                    c.validate_query(query)
                    work_key = query_work_key(query, state["gap_leads"])
                    if work_key in attempted or any(key == work_key for key, _ in selected):
                        state.setdefault("deduplicated_queries", []).append(
                            query.model_dump(mode="json")
                        )
                        continue
                    retained = await c.retained_query_documents(query)
                    if retained:
                        document_ids, pending_ids = retained
                        reuse_key = "retained:" + digest(
                            json.dumps(
                                [
                                    sorted(document_ids),
                                    sorted(query.requirement_ids),
                                    sorted(pending_ids),
                                ]
                            )
                        )
                        if pending_ids and reuse_key not in attempted:
                            state.setdefault("pending_processing", []).append(
                                {
                                    "document_ids": sorted(document_ids),
                                    "requirement_ids": query.requirement_ids,
                                    "focus_text": query.query,
                                    "provided_known": True,
                                }
                            )
                        state.setdefault("retained_source_reuse", []).append(
                            {
                                "query": query.model_dump(mode="json"),
                                "document_ids": sorted(document_ids),
                                "pending_passage_ids": sorted(pending_ids),
                                "reason": "Requested originals already retained; reuse available passages without a new external search",
                            }
                        )
                        attempted.update({work_key, reuse_key})
                        state["attempted_work"] = sorted(attempted)
                        continue
                    if c.round >= c.config.max_rounds or acquisition_limited:
                        item = {
                            "query": query.model_dump(mode="json"),
                            "reason": "Acquisition allowance exhausted; external query deferred",
                        }
                        if item not in state.setdefault("deferred_queries", []):
                            state["deferred_queries"].append(item)
                        continue
                    selected.append((work_key, query))
                selected.sort(
                    key=lambda item: item[0] != state.get("fetching_page", {}).get("work_key")
                )
                pending = state.get("pending_processing", [])
                eligible_pending = [
                    index
                    for index, item in enumerate(pending)
                    if tuple(item.get("document_ids", [])) not in stalled_frontiers
                    and (
                        not assessments
                        or unresolved.intersection(item.get("requirement_ids", []))
                        or item.get("methodology_required")
                    )
                ]
                known_index = next(
                    (i for i in eligible_pending if pending[i].get("provided_known")), None
                )
                resumed = (
                    pending.pop(known_index)
                    if known_index is not None
                    else pending.pop(eligible_pending[0])
                    if eligible_pending
                    and (
                        not selected
                        or not (
                            set(selected[0][1].requirement_ids)
                            - {k for q in uses for k in q.requirement_ids}
                        )
                    )
                    else None
                )
                if not selected and not resumed:
                    if coverage.get("stop_reason") not in {
                        "coverage_provider_unavailable",
                        "coverage_stage_budget_exhausted",
                        "resource_limit",
                    }:
                        coverage["stop_reason"] = (
                            "resource_limit"
                            if acquisition_limited
                            else "methodology_obligations_unmet"
                            if coverage.get("criteria_satisfied")
                            and any(
                                not item.get("satisfied")
                                for item in coverage.get("methodology_obligations", [])
                            )
                            else "no_new_question_directed_work"
                        )
                    break
                if not acquisition_limited:
                    state["queued_queries"] = [
                        {"work_key": k, "query": q.model_dump(mode="json")} for k, q in selected
                    ]
                if resumed:
                    state["active_processing"] = resumed
                await c.checkpoint("acquisition_question_state", state)
                newly_acquired: set[str] = (
                    set(resumed.get("document_ids", [])) if resumed else set()
                )
                focus: set[str] = set(resumed.get("requirement_ids", [])) if resumed else set()
                if resumed and assessments and not resumed.get("methodology_required"):
                    focus &= unresolved
                focus_text: list[str] = [resumed["focus_text"]] if resumed else []
                methodology_required = bool(resumed and resumed.get("methodology_required"))
                did_dispatch_search = False
                new_search_requests = 0
                dispatch_queries = [] if resumed else selected[: c.config.queries_per_round]
                discovery_subjects = {i for _, q in selected for i in q.requirement_ids} | {
                    k
                    for k in unresolved & criterion_ids
                    if assessments.get(k, {}).get("reassessment_incomplete")
                }
                round_focus: set[str] = set()
                for work_key, query in dispatch_queries:
                    if set(query.requirement_ids) <= round_focus and any(
                        assessments.get(k, {}).get("reassessment_incomplete") for k in unresolved
                    ):
                        continue
                    round_focus.update(query.requirement_ids)
                    if (
                        len(c.queries) >= c.config.max_queries
                        and c.search_key(query) not in c.queries
                    ):
                        await defer(
                            "acquisition",
                            BudgetExhausted(
                                "Cumulative query ceiling reached; queued work preserved"
                            ),
                        )
                        break
                    try:
                        saved_work = state.get("fetching_page", {})
                        resuming_page = saved_work.get("work_key") == work_key
                        if resuming_page:
                            before, target = (
                                set(saved_work["baseline_document_ids"]),
                                saved_work["target"],
                            )
                        else:
                            capacity = await c.source_capacity()
                            searched = {k for q in uses for k in q.requirement_ids}
                            unseen = discovery_subjects - searched - set(query.requirement_ids)
                            if (
                                unseen
                                and set(query.requirement_ids) <= searched
                                and capacity <= len(unseen)
                            ):
                                continue  # Leave the remaining first-source slots for uncovered subjects.
                            target = min(2, max(1, capacity // (1 + len(unseen))))
                            before = {r.document_id for r in c.documents.values() if r.document_id}
                            state["fetching_page"] = {
                                "work_key": work_key,
                                "baseline_document_ids": sorted(before),
                                "target": target,
                            }
                            await c.checkpoint("acquisition_question_state", state)
                        was_cached = c.search_key(query) in c.queries
                        page = await c.search(query)
                        did_dispatch_search = True
                        new_search_requests += not was_cached
                        added: set[str] = set()
                        for result in c.ranked_results(query, page.results):
                            await c.acquire(result.url, result.title, query)
                            try:
                                url = canonical_url(result.url)
                            except ValueError:
                                url = result.url
                            receipt = c.documents.get(digest(url))
                            if (
                                receipt
                                and receipt.document_id
                                and receipt.document_id not in before
                                and receipt.document_id in await c.usable_sources([receipt])
                            ):
                                added.add(receipt.document_id)
                            if len(added) >= target:
                                break
                        uses.append(query)
                        if added:
                            front = {
                                "document_ids": sorted(added),
                                "requirement_ids": query.requirement_ids,
                                "focus_text": query.query,
                                "methodology_required": work_key in mandatory_query_keys,
                            }
                            if newly_acquired:
                                pending.append(front)
                                state["pending_processing"] = pending
                            else:
                                newly_acquired = added
                                focus = set(query.requirement_ids)
                                focus_text = [query.query]
                                methodology_required = bool(front["methodology_required"])
                        state.pop("fetching_page", None)
                        attempted.add(work_key)
                        state.setdefault("completed_queries", []).append(work_key)
                        state["attempted_work"] = sorted(attempted)
                        state["active_processing"] = {
                            "document_ids": sorted(newly_acquired),
                            "requirement_ids": sorted(focus),
                            "focus_text": " ".join(focus_text),
                            "methodology_required": methodology_required,
                        }
                        await c.checkpoint("acquisition_question_state", state)
                    except (BudgetExhausted, ExecutionDeadlineError) as error:
                        await defer("acquisition", error)
                        break
                if new_search_requests:
                    c.round += 1
                    state["round"] = c.round
                    await c.checkpoint(
                        "acquisition_round", {"round": c.round, "config_hash": c.config_hash}
                    )
                if focus and (newly_acquired or resumed):
                    text = " ".join([*(c.requirements[i] for i in focus), *focus_text])
                    focus_key = digest(json.dumps(sorted(focus)))
                    frontier = {
                        "document_ids": sorted(newly_acquired),
                        "requirement_ids": sorted(focus),
                        "focus_text": " ".join(focus_text),
                        "methodology_required": methodology_required,
                        **(
                            {
                                key: resumed[key]
                                for key in ("passage_ids", "context_passage_ids")
                                if key in resumed
                            }
                            if resumed
                            else {}
                        ),
                    }
                    state["active_processing"] = frontier
                    await c.checkpoint("acquisition_question_state", state)
                    interrupted = False
                    extraction: dict[str, Any] = {}
                    verification: dict[str, Any] = {}
                    try:
                        extraction = await evidence.extract(
                            c,
                            max_batches=2,
                            requirement_ids=focus,
                            source_document_ids=newly_acquired or None,
                            max_passages=24,
                            verification_max_groups=0,
                            focus_text=text,
                            focus_key=focus_key,
                            passage_ids=set(resumed["passage_ids"])
                            if resumed and "passage_ids" in resumed
                            else None,
                            context_passage_ids=set(resumed.get("context_passage_ids", []))
                            if resumed
                            else None,
                        )
                    except (BudgetExhausted, ExecutionDeadlineError) as error:
                        interrupted = True
                        await defer("extraction", error)
                    try:
                        verification = await evidence.verify(
                            c,
                            max_groups=2,
                            requirement_ids=focus,
                            source_document_ids=newly_acquired or None,
                            focus_text=text,
                            focus_key=focus_key,
                            new_only=True,
                        )
                    except (BudgetExhausted, ExecutionDeadlineError) as error:
                        interrupted = True
                        await defer("verification", error)
                    state.pop("active_processing", None)
                    if (
                        interrupted
                        or extraction.get("pending_available")
                        or verification.get("remaining_selected_links")
                    ) and frontier not in pending:
                        pending.append(frontier)
                    state["pending_processing"] = pending
                    await c.checkpoint("acquisition_question_state", state)
                # Two already actionable, distinct subjects can be processed together.
                # Reassess at the next decision or at closing, without a sweep in between.
                if not state.get("assessment_pending") and any(
                    set(item["requirement_ids"]) & (unresolved - focus)
                    and tuple(item["document_ids"]) not in stalled_frontiers
                    for item in state.get("pending_processing", [])
                ):
                    state.update(assessment_pending=True, attempted_work=sorted(attempted))
                    await c.checkpoint("acquisition_question_state", state)
                    continue
                state.pop("assessment_pending", None)
                updated = await answers.assess_questions(
                    c, pc, gap_leads=approved_leads, phase="progress"
                )
                coverage = updated
                state["coverage"] = coverage
                state["gap_leads"] = deduplicate_gaps(
                    [*state["gap_leads"], *coverage.get("question_gaps", [])]
                )
                state["attempted_work"] = sorted(attempted)
                await c.checkpoint("acquisition_question_state", state)
                improved = answers_improved(prior_coverage, coverage)
                if resumed and not improved:
                    stalled_frontiers.add(tuple(resumed.get("document_ids", [])))
                if not coverage.get("complete") and (
                    (not did_dispatch_search and not resumed)
                    or (
                        not improved
                        and not any(
                            tuple(item["document_ids"]) not in stalled_frontiers
                            and set(item["requirement_ids"]) - focus
                            for item in state.get("pending_processing", [])
                        )
                        and not any(
                            set(q["requirement_ids"]) - focus
                            and query_work_key(SearchQuery.model_validate(q), []) not in attempted
                            for q in updated.get("followup_queries", [])
                        )
                    )
                ):
                    if coverage.get("stop_reason") not in {
                        "coverage_provider_unavailable",
                        "coverage_stage_budget_exhausted",
                        "resource_limit",
                    }:
                        coverage["stop_reason"] = (
                            "resource_limit" if acquisition_limited else "no_answer_progress"
                        )
                    break
            if not coverage.get("complete") and (
                state.pop("assessment_pending", False)
                or coverage.get("assessment_phase") in {"initial", "progress"}
            ):
                stop_reason = coverage.get("stop_reason")
                coverage = await answers.assess_questions(c, pc, gap_leads=approved_leads)
                if coverage.get("stop_reason") == "requirements_unresolved" and stop_reason in {
                    "no_answer_progress",
                    "no_new_question_directed_work",
                    "resource_limit",
                }:
                    coverage["stop_reason"] = stop_reason
            if (
                not coverage.get("complete")
                and not c.continuation.get("retained_only")
                and c.round >= c.config.max_rounds
                and coverage.get("stop_reason")
                not in {
                    "coverage_provider_unavailable",
                    "coverage_stage_budget_exhausted",
                    "resource_limit",
                }
            ):
                coverage["stop_reason"] = "acquisition_round_limit"
            coverage["deferred_stages"] = state.get("deferred_stages", [])
            coverage["provisional_gap_leads"] = state.get("gap_leads", [])
            await c.checkpoint("question_coverage_v2", coverage)
            try:
                policy = c.config.question_driven
                limit = policy.stages.get("criticism") if policy and policy.enabled else None
                if limit and (not limit.max_model_calls or not limit.max_cost_usd):
                    raise BudgetExhausted("Optional criticism has no allocated resource allowance")
                critique = await answers.review_material_conclusions(
                    c, coverage, max_groups=1, max_originals=4
                )
                coverage["material_criticism"] = critique
                reviews = critique.get("reviews", [])
                critic_gaps = deduplicate_gaps(
                    [
                        *critique.get("gaps", []),
                        *(gap for review in reviews for gap in review.get("gaps", [])),
                    ]
                )
                conflicts = [
                    pair for review in reviews for pair in review.get("contradictions", [])
                ]
                needs_human = bool(
                    critique.get("needs_human") or any(r.get("needs_human") for r in reviews)
                )
                if critic_gaps or critique.get("critical_blocker") or conflicts or needs_human:
                    coverage["complete"] = False
                    coverage.setdefault("gaps", []).extend(g["text"] for g in critic_gaps)
                    coverage["contradictions"] = conflicts
                    if needs_human:
                        coverage.setdefault("human_questions", []).append(
                            "Material conclusion review requires human validation; no decision has been approved"
                        )
                    coverage["stop_reason"] = "material_conclusion_deficiencies"
            except Exception as error:
                if not (
                    isinstance(
                        error,
                        (
                            BudgetExhausted,
                            ExecutionDeadlineError,
                            ApplicationContextError,
                            ProviderFailure,
                        ),
                    )
                    or output_failure(error)
                ):
                    raise
                await defer("criticism", error)
            coverage["deferred_stages"] = state.get("deferred_stages", [])
        except Exception as error:
            progress = getattr(c, "question_coverage_progress", {})
            if progress.get("requirements"):
                prior = {r["requirement_id"]: r for r in coverage.get("requirements", [])}
                prior.update({r["requirement_id"]: r for r in progress["requirements"]})
                coverage["requirements"] = list(prior.values())

            if isinstance(error, (BudgetExhausted, ExecutionDeadlineError)) or output_failure(
                error
            ):
                coverage["complete"] = False
                coverage["stop_reason"] = (
                    "resource_limit"
                    if isinstance(error, (BudgetExhausted, ExecutionDeadlineError))
                    else "model_output_repair_exhausted"
                )
            else:
                technical = True
                # Operational failures can leave reportable verified knowledge. Unknown
                # errors and failed trust checks must block publication.
                report_allowed = report_allowed and isinstance(
                    error, (ApplicationContextError, ProviderFailure)
                )
                coverage["complete"] = False
                coverage["stop_reason"] = "technical_processing_failure"
            coverage.setdefault("gaps", []).append(f"{type(error).__name__}: {error}")
            answered = {r["requirement_id"] for r in coverage.get("requirements", [])}
            if set(c.requirements) - answered:
                coverage.setdefault("requirements", []).extend(
                    [
                        {
                            "requirement_id": i,
                            "requirement": text,
                            "state": "unresolved",
                            "satisfied": False,
                            "provisional_answer": "Assessment incomplete; no answer inferred.",
                            "evidence_ids": [],
                            "gaps": [],
                        }
                        for i, text in c.requirements.items()
                        if i not in answered
                    ]
                )
        coverage["technical_failure"] = technical
        state["coverage"] = coverage
        await c.checkpoint("acquisition_question_state", state)
        outcome = {
            "coverage": coverage,
            "config_hash": c.config_hash,
            "controller_protocol": PROTOCOL,
            "orchestration": PROTOCOL,
        }
        # The research outcome survives writer failure or interruption.
        await c.checkpoint("acquisition_outcome", outcome)
        if report_allowed:
            factual = await answers.synthesize_research(c, coverage)
            report = factual["report"]
        return AcquisitionOutcome(
            ResearchResult(
                report=report,
                status="completed" if coverage.get("complete") else "partial",
                provider="evidence-first",
                diagnostics={"stage": "question_driven", "coverage": coverage},
                usage={
                    "usage_complete": True,
                    "worker_total_cost_complete": True,
                    "accounted_in_stage_receipts": True,
                },
            ),
            bool(coverage.get("complete")),
            coverage,
            technical,
        )
