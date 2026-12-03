"""Versioned continuation of existing acquisition; durable units, bounded corrections."""

from __future__ import annotations

import json
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select

from research_engine.agents.acquisition import SearchPlan, SearchQuery
from research_engine.config import Configuration
from research_engine.db.models import AgentExecution, Artifact, AuditEvent, ResearchRun
from research_engine.project_config import ProjectResearchConfig
from research_engine.providers.diagnostics import ExecutionDeadlineError, OperationValidationError
from research_engine.providers.openai import ProviderFailure
from research_engine.services.acquisition import AcquisitionOutcome, EvidenceAcquisition
from research_engine.services.acquisition_extraction_v2 import ExtractionV2Mixin
from research_engine.services.acquisition_reporting_v2 import ReportingV2Mixin, passage_accounting
from research_engine.services.budgets import BudgetExhausted
from research_engine.services.processing_revision import compatible_processing
from research_engine.services.search import request_key, request_parameters
from research_engine.workers.base import WorkerResult

OUTPUT_CATEGORIES = {
    "source_reference_validation",
    "search_plan_validation",
    "structured_output_validation",
    "refusal",
    "incomplete_response",
}


def correction_feedback(details: dict[str, Any]) -> dict[str, Any]:
    """Bound diagnostics, never evidence; full failures stay in operation history."""
    if len(json.dumps(details, ensure_ascii=False, default=str)) <= 3500:
        return details
    validation = details.get("validation") or details.get("failure", {}).get("validation") or {}
    items = validation.get("actual", []) if isinstance(validation, dict) else validation
    fields = []
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict):
                fields.append(
                    {
                        "field": item.get("field", item.get("loc")),
                        "actual": str(item.get("actual", item.get("type", "")))[:100],
                    }
                )
    return {
        "message": str(
            details.get("message")
            or details.get("failure", {}).get("message", "Invalid model output")
        )[:600],
        "validation_fields": fields[:20],
        "expected": "Exact identifiers/schema supplied in the unchanged request registry",
        "diagnostics_bounded": True,
        "full_diagnostic": "Preserved failed operation and rejected response artifact",
    }


def recoverable_output(exc: Exception) -> bool:
    if isinstance(exc, (OperationValidationError, ValidationError)):
        return True
    if isinstance(exc, ProviderFailure):
        return bool(exc.attempts) and all(
            a.get("category") in OUTPUT_CATEGORIES for a in exc.attempts
        )
    return False


class EvidenceAcquisitionV2(ExtractionV2Mixin, ReportingV2Mixin, EvidenceAcquisition):
    async def model(
        self, key: str, role: str, schema: Any, context: dict[str, Any], *, validate: Any = None
    ) -> Any:
        feedback: dict[str, Any] | None = None
        last: Exception | None = None
        prefix = f"epoch:{self.epoch}:" if self.epoch else ""
        for correction in range(self.config.semantic_correction_attempts + 1):
            name = key if correction == 0 else f"{key}:repair:{correction}"
            guard_name = name
            guard_recovery = 0
            while True:
                operation_key = f"{prefix}{self.task_id}:acquisition:{name}"
                async with self.engine.db.transaction() as s:
                    old = await s.scalar(
                        select(AgentExecution).where(
                            AgentExecution.run_id == self.run_id,
                            AgentExecution.operation_key == operation_key,
                        )
                    )
                    undispatched_guard = bool(
                        old
                        and old.status == "failed"
                        and old.error in {"BudgetExhausted", "StageBudgetExhausted"}
                        and old.provenance.get("failure", {}).get("dispatched") is False
                    )
                    if undispatched_guard:
                        dispatched = await s.scalar(
                            select(AuditEvent.id).where(
                                AuditEvent.project_id == self.project_id,
                                AuditEvent.run_id == self.run_id,
                                AuditEvent.event == "provider_dispatch_started",
                                AuditEvent.details["execution_id"].astext == str(old.id),
                            )
                        )
                        undispatched_guard = dispatched is None
                if not undispatched_guard:
                    break
                # Preserve every failed preflight unchanged. The sibling still
                # passes the normal model-call and financial guards in super().
                guard_recovery += 1
                name = f"{guard_name}:guard-recovery:{guard_recovery}"
            if old and old.status == "failed":
                failure = old.provenance.get("failure", {})
                if old.error == "StageBudgetExhausted":
                    raise BudgetExhausted("Prior stage dispatch reached its aggregate resource ceiling; preserved receipts must be reconciled before further work")
                attempts = failure.get("attempts", [])
                category = failure.get("category") or (
                    attempts[-1].get("category") if attempts else None
                )
                if category == "output_token_limit":
                    raise ProviderFailure(
                        role,
                        [],
                        old.provenance.get("usage_receipts", []),
                        attempts=attempts,
                        request=failure.get("request", {}),
                    )
                if category not in OUTPUT_CATEGORIES:
                    raise ValueError(
                        f"Prior {name} failed outside recoverable model output; technical review required"
                    )
                feedback = {
                    "failure": failure,
                    "rejected_response": old.output,
                    "correction_attempt": correction + 1,
                }
                continue
            attempt_context = {**context}
            if feedback:
                attempt_context["correction"] = {
                    **correction_feedback(feedback),
                    "instruction": "Correct only the reported model-output errors. Use exact supplied identifiers and schema. Do not loosen evidence or source restrictions.",
                }
            try:
                return await super().model(name, role, schema, attempt_context, validate=validate)
            except Exception as exc:
                if not recoverable_output(exc):
                    raise
                last = exc
                detail = getattr(exc, "failure_diagnostics", {})
                feedback = {
                    "message": str(exc),
                    "validation": detail.get("validation"),
                    "attempts": detail.get("attempts", []),
                    "rejected_response": getattr(exc, "output_artifact", None),
                    "correction_attempt": correction + 1,
                }
        if last is not None:
            raise last
        raise OperationValidationError(
            "Bounded semantic corrections exhausted in prior execution",
            {},
            {},
            stage=key,
            validation=feedback,
        )

    async def _revision(self) -> None:
        async with self.engine.db.transaction() as s:
            run = await s.get(ResearchRun, self.run_id)
            assert run
            revision = run.provenance.get("processing_revision")
        if not revision:
            if self.config.question_driven and self.config.question_driven.enabled:
                # A fresh explicitly configured run has no historical processing
                # revision. apply_inputs still enforces its frozen fingerprint.
                return
            raise ValueError("Version 2 requires its explicit processing compatibility revision")
        original = Configuration.model_validate(revision["original_settings"])
        if revision["processing_config_hash"] != self.config_hash or not compatible_processing(
            original, self.engine.config
        ):
            raise ValueError(
                "Processing revision is incompatible with frozen research or permissions"
            )
        self.compatible_original_hash = revision["original_config_hash"]

    async def _queue(self) -> dict[str, Any] | None:
        async with self.engine.db.transaction() as s:
            rows = list(
                await s.scalars(
                    select(Artifact)
                    .where(
                        Artifact.run_id == self.run_id,
                        Artifact.task_id == self.task_id,
                        Artifact.kind == "acquisition_queue_v2",
                    )
                    .order_by(Artifact.created_at.desc(), Artifact.id.desc())
                )
            )
        for row in rows:
            value = json.loads(
                self.engine.artifacts.read(self.project_id, row.location, row.content_hash)
            )
            if value.get("investigation_epoch") == self.epoch:
                return dict(value)
        return None

    async def run(
        self, brief: dict[str, Any], document_paths: list[str], pc: ProjectResearchConfig
    ) -> AcquisitionOutcome:
        if self.config.question_driven and self.config.question_driven.enabled:
            from research_engine.services.acquisition_questions import run_questions

            return await run_questions(self, brief, document_paths, pc)
        coverage: dict[str, Any] = {
            "complete": False,
            "gaps": [],
            "requirements": [],
            "human_questions": [],
            "stop_reason": "processing_incomplete",
        }
        technical = False
        report = ""
        try:
            await self._revision()
            await self.load_inputs(brief, document_paths, pc)
            await super().restore()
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
            for document in self.inputs["document_manifests"]:
                if document.get("excluded"):
                    self.limit_gaps.append(document["excluded"])
                else:
                    await self.acquire(
                        "https://documents.invalid/" + document["hash"],
                        document["title"],
                        local=__import__("pathlib").Path(document["path"]),
                    )
            await self.restore_processing_v2()
            for url in dict.fromkeys(
                [
                    *self.engine.config.research.source_urls,
                    *self.config.scope.known_original_urls,
                    *self.plan.known_original_urls,
                ]
            ):
                await self.acquire(url, url)
            queue = await self._queue()
            queries = (
                self.plan.queries
                if queue is None
                else [SearchQuery.model_validate(q) for q in queue["queries"]]
            )
            self.round = max(self.round, int(queue["round"]) if queue else 0)
            if queue and queue.get("stage") == "report":
                coverage = queue["coverage"]
            else:
                # A recovered corpus may be dominated by one jurisdiction.
                # Review its accumulated evidence before another bulk sweep;
                # completed assessment operations remain content-key cached.
                if self.processed and all(
                    request_key(request_parameters(q, self.config)) in self.queries for q in queries
                ):
                    coverage = await self.assess(pc)
                    self.focus_requirement_ids = {
                        r["requirement_id"] for r in coverage["requirements"] if not r["satisfied"]
                    }
                    targeted = [
                        SearchQuery.model_validate(q)
                        for q in coverage.get("followup_queries", [])
                        if request_key(
                            request_parameters(SearchQuery.model_validate(q), self.config)
                        )
                        not in self.queries
                    ]
                    if targeted and self.round + 1 < self.config.max_rounds:
                        queries = targeted
                        self.round += 1
                        await self.checkpoint(
                            "acquisition_queue_v2",
                            {
                                "round": self.round,
                                "stage": "acquiring",
                                "queries": [q.model_dump(mode="json") for q in queries],
                                "coverage": coverage,
                            },
                        )
                for round_index in range(self.round, self.config.max_rounds):
                    self.round = round_index
                    await self.checkpoint(
                        "acquisition_queue_v2",
                        {
                            "round": self.round,
                            "stage": "acquiring",
                            "queries": [q.model_dump() for q in queries],
                        },
                    )
                    new_queries = 0
                    for q in queries:
                        self.validate_query(q)
                        if request_key(request_parameters(q, self.config)) in self.queries:
                            continue
                        if (
                            len(self.queries) >= self.config.max_queries
                            or new_queries >= self.config.queries_per_round
                        ):
                            self.limit_gaps.append(
                                "Search resource ceiling left queued queries unresolved"
                            )
                            break
                        page = await self.search(q)
                        new_queries += 1
                        for result in page.results:
                            await self.acquire(result.url, result.title, q)
                    working_limit: int | None = 4
                    while True:
                        before = len(self.processed)
                        await self.verify()
                        await self.extract(max_batches=working_limit)
                        await self.verify()
                        coverage = await self.assess(pc)
                        self.focus_requirement_ids = {
                            r["requirement_id"]
                            for r in coverage["requirements"]
                            if not r["satisfied"]
                        }
                        new_targeted = any(
                            request_key(
                                request_parameters(SearchQuery.model_validate(q), self.config)
                            )
                            not in self.queries
                            for q in coverage.get("followup_queries", [])
                        )
                        if (
                            coverage["complete"]
                            or coverage.get("human_questions")
                            or new_targeted
                            or not getattr(self, "extraction_focus", {}).get("pending_available")
                            or len(self.processed) == before
                        ):
                            break
                        # Processing groups do not consume acquisition rounds.
                        # Pending originals stay registered and available; a
                        # resource guard can still return the full partial report.
                        # Once this requirement review proposes no new queries,
                        # finish its prioritised queue before another whole-
                        # corpus assessment; do not pay for one every four groups.
                        working_limit = None
                    if (
                        coverage["complete"]
                        or not coverage.get("additional_research_justified")
                        or coverage.get("human_questions")
                    ):
                        break
                    queries = [
                        SearchQuery.model_validate(q) for q in coverage.get("followup_queries", [])
                    ]
                    if not any(
                        request_key(request_parameters(q, self.config)) not in self.queries
                        for q in queries
                    ):
                        coverage["stop_reason"] = "no_new_justified_queries"
                        break
                    await self.checkpoint(
                        "acquisition_queue_v2",
                        {
                            "round": self.round + 1,
                            "stage": "acquiring",
                            "queries": [q.model_dump() for q in queries],
                        },
                    )
                else:
                    coverage["stop_reason"] = "acquisition_round_limit"
                await self.checkpoint(
                    "acquisition_queue_v2",
                    {"round": self.round, "stage": "report", "queries": [], "coverage": coverage},
                )
            report = await self.synthesis(coverage)
        except Exception as exc:
            if isinstance(exc, (BudgetExhausted, ExecutionDeadlineError)) or recoverable_output(
                exc
            ):
                coverage.update(
                    complete=False,
                    stop_reason="resource_limit"
                    if isinstance(exc, (BudgetExhausted, ExecutionDeadlineError))
                    else "model_output_repair_exhausted",
                )
                coverage["gaps"] = [*coverage.get("gaps", []), str(exc)]
            else:
                technical = True
                coverage.update(
                    complete=False,
                    stop_reason="technical_processing_failure",
                    failure_type=type(exc).__name__,
                )
                coverage["gaps"] = [
                    *coverage.get("gaps", []),
                    f"Technical processing failed: {type(exc).__name__}",
                ]
        # Persisted evidence always has a usable report even when no paid writer fits.
        _, retained_passages = await self._reporting_records()
        counts = passage_accounting(retained_passages, self.processed)
        coverage["processing"] = counts
        coverage["unprocessed_passages"] = counts["pending_available_passages"]
        coverage["withheld_passages"] = counts["withheld_passages"]
        coverage["pending_passage_ids"] = sorted(
            str(p.id)
            for p in retained_passages
            if p.text is not None
            and not p.provenance.get("policy_scope_hold")
            and str(p.id) not in self.processed
        )
        if not coverage.get("requirements"):
            coverage["requirements"] = [
                {
                    "requirement_id": key,
                    "requirement": text,
                    "satisfied": False,
                    "assessment_status": "unresolved",
                    "rationale": "No completed requirement assessment; retained evidence remains available",
                    "evidence_ids": [],
                }
                for key, text in self.requirements.items()
            ]
        if not report:
            report = await self.partial_report(
                coverage, coverage.get("stop_reason", "processing_incomplete")
            )
        coverage["technical_failure"] = technical
        await self.checkpoint(
            "acquisition_outcome",
            {
                "coverage": coverage,
                "report": report,
                "config_hash": self.config_hash,
                "processing_version": 2,
            },
        )
        return AcquisitionOutcome(
            WorkerResult(
                report=report,
                status="completed" if coverage.get("complete") else "partial",
                diagnostics={
                    "stage": "processing_v2",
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
            bool(coverage.get("complete")),
            coverage,
            technical,
        )
