"""Bounded factual assessment and deterministic, fully cited research documents.

Generated layouts never become new factual assertions. Every finding rendered is a
persisted claim, and the application binds citations and classifications itself.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy import select

from research_engine.agents.acquisition import SearchQuery
from research_engine.agents.acquisition_reporting_v2 import (
    CoverageReview,
    FactualReview,
    QuestionAssessment,
    QuestionGap,
    ReportSection,
    ReportStatement,
)
from research_engine.agents.schemas import Critique, ResearchGap
from research_engine.db.models import (
    AcquisitionDocument,
    Artifact,
    Claim,
    Evidence,
    Source,
    SourcePassage,
)
from research_engine.project_config import ProjectResearchConfig
from research_engine.providers.diagnostics import ExecutionDeadlineError, OperationValidationError
from research_engine.providers.openai import ProviderFailure
from research_engine.services.acquisition_store import digest
from research_engine.services.budgets import BudgetExhausted
from research_engine.services.source_authority import document_authority


def applicability_ids(
    value: str | None, expected: list[str], explicit: list[str] | None = None
) -> list[str]:
    """Match explicit operational places; an EU legal origin is never national applicability."""
    if explicit is not None:
        if not set(explicit) <= set(expected):
            raise ValueError("Unknown operational applicability identifier")
        return sorted(set(explicit))
    if not value:
        return []
    return [
        name
        for name in expected
        if re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", value, re.I)
    ]


def passage_accounting(passages: list[Any], processed: set[str]) -> dict[str, int]:
    unique = {str(p.id): p for p in passages}
    held = {
        i for i, p in unique.items() if p.text is not None and p.provenance.get("policy_scope_hold")
    }
    available = {i for i, p in unique.items() if p.text is not None and i not in held}
    done = available & processed
    return {
        "registered_passages": len(unique),
        "available_passages": len(available),
        "processed_passages": len(done),
        "pending_available_passages": len(available - done),
        "withheld_passages": sum(p.text is None for p in unique.values()),
        "permission_held_passages": len(held),
        "historically_retained_passages": sum(p.text is not None for p in unique.values()),
        "external_available_passages": sum(
            i in available and p.provenance.get("origin") != "imported" for i, p in unique.items()
        ),
        "imported_available_passages": sum(
            i in available and p.provenance.get("origin") == "imported" for i, p in unique.items()
        ),
    }


def bounded_groups(
    rows: list[dict[str, Any]], max_chars: int = 24000
) -> list[list[dict[str, Any]]]:
    """Keep complete records. A large single record receives its own group, never a prefix."""
    groups: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    for row in rows:
        if len(json.dumps(row, ensure_ascii=False)) > 45000:
            raise ValueError("One complete assessment record exceeds the authorized context")
        candidate = [*current, row]
        if current and len(json.dumps(candidate, ensure_ascii=False)) > max_chars:
            groups.append(current)
            current = []
        current.append(row)
    if current:
        groups.append(current)
    return groups


def request_groups(
    rows: list[dict[str, Any]],
    context: Callable[[list[dict[str, Any]]], dict[str, Any]],
    max_chars: int = 54000,
) -> list[list[dict[str, Any]]]:
    """Pack whole records against the actual serialized request, including indexes."""
    groups: list[list[dict[str, Any]]] = []
    group: list[dict[str, Any]] = []
    for row in rows:
        candidate = [*group, row]
        if group and len(json.dumps(context(candidate), ensure_ascii=False)) > max_chars:
            groups.append(group)
            group = []
        if len(json.dumps(context([row]), ensure_ascii=False)) > max_chars:
            raise ValueError("One complete reporting record exceeds authorized model context")
        group.append(row)
    if group:
        groups.append(group)
    return groups


def recoverable_output_error(error: Exception) -> bool:
    if isinstance(error, OperationValidationError):
        return True
    return (
        isinstance(error, ProviderFailure)
        and bool(error.attempts)
        and error.attempts[-1].get("category")
        in {"structured_output_validation", "output_token_limit", "incomplete_response", "refusal"}
    )


def classification(claim: dict[str, Any], evidence: list[dict[str, Any]]) -> str:
    if claim["kind"] == "inference":
        return "inference"
    if claim["kind"] in {"assumption", "hypothesis", "estimate", "strategic_preference"}:
        return "assumption"
    verified = [e for e in evidence if e["status"] == "verified"]
    if any(e["stance"] == "opposing" for e in verified):
        return "contradictory"
    if (
        claim["kind"] == "reported_unverified"
        and claim["status"] == "supported"
        and any(
            e["stance"] == "supporting"
            and e.get("verification_target") == "original_document_statement"
            for e in verified
        )
    ):
        return "verified_original_statement"
    if (
        claim["kind"] == "direct"
        and claim["status"] == "supported"
        and any(e["stance"] == "supporting" for e in verified)
    ):
        return "verified"
    return "provisional"


def markdown_text(value: str) -> str:
    """Render model/source text literally; only application-built citations are active."""
    return re.sub(r"([\\`*_{}\[\]<>#])", r"\\\1", value)


def validate_report_section(value: ReportSection, records: list[dict[str, Any]]) -> None:
    allowed = {c["id"]: c for c in records}
    ids = [s.claim_id for s in value.statements]
    if len(ids) != len(set(ids)) or set(ids) != set(allowed):
        raise ValueError("Report statements must cover every supplied claim ID exactly once")
    for i, statement in enumerate(value.statements):
        claim = allowed[statement.claim_id]
        evidence = {e["id"]: e for e in claim["evidence"]}
        if statement.classification != claim["required_classification"]:
            raise ValueError(
                f"statements[{i}].classification must be {claim['required_classification']}"
            )
        if len(statement.evidence_ids) != len(set(statement.evidence_ids)) or not set(
            statement.evidence_ids
        ) <= set(evidence):
            raise ValueError(
                f"statements[{i}].evidence_ids contains a foreign or duplicated reference"
            )
        if set(statement.evidence_ids) != set(evidence):
            raise ValueError(
                f"statements[{i}].evidence_ids omitted supplied support or contrary evidence"
            )
        if statement.classification in {"verified", "verified_original_statement"} and not any(
            evidence[key]["status"] == "verified" and evidence[key]["stance"] == "supporting"
            for key in statement.evidence_ids
        ):
            raise ValueError(f"statements[{i}] cannot promote unsupported evidence")


class ReportingV2Mixin:
    engine: Any
    config: Any
    project_id: uuid.UUID
    run_id: uuid.UUID
    task_id: uuid.UUID
    inputs: dict[str, Any]
    requirements: dict[str, str]
    documents: dict[str, Any]
    processed: set[str]
    queries: dict[str, SearchQuery]
    round: int
    plan: Any
    factual_critique: Critique | None
    limit_gaps: list[str]
    question_coverage_progress: dict[str, Any]
    model: Callable[..., Awaitable[Any]]
    checkpoint: Callable[..., Awaitable[None]]
    validate_query: Callable[[SearchQuery], None]

    async def _safe_reporting_model(
        self,
        key: str,
        role: str,
        schema: Any,
        context: dict[str, Any],
        *,
        validate: Callable[[Any], None],
    ) -> Any:
        try:
            return await self.model(key, role, schema, context, validate=validate)
        except Exception as error:
            if not recoverable_output_error(error):
                raise
            failure = {
                "operation": key,
                "stage": role,
                "reason": "Model-output correction attempts exhausted",
                "error_type": type(error).__name__,
            }
            self.reporting_failures = [*getattr(self, "reporting_failures", []), failure]
            await self.checkpoint("acquisition_reporting_gap_v2", failure)
            if schema is FactualReview:
                return FactualReview(
                    processed_claim_ids=[],
                    gaps=[
                        ResearchGap(
                            kind="incomplete_coverage",
                            text=f"Factual review incomplete: {key}",
                            retry_original=True,
                        )
                    ],
                    contradictions=[],
                    inspect_evidence_ids=[],
                    critical_blocker=False,
                    needs_human=False,
                    rationale="Recoverable model output failure; unrelated groups continue",
                )
            if schema is CoverageReview:
                return CoverageReview(
                    requirement_id=context["requirement_id"],
                    covered_input_ids=[r["id"] for r in context["inputs"]],
                    satisfied=False,
                    evidence_ids=[],
                    gaps=[f"Coverage assessment output failed after bounded correction: {key}"],
                    human_questions=[],
                    followup_queries=[],
                    additional_research_justified=False,
                    rationale="Coverage not established; model output repair exhausted",
                )
            if schema is ReportSection:
                return ReportSection(
                    title="Persisted findings",
                    statements=[
                        ReportStatement(
                            claim_id=r["id"],
                            evidence_ids=[e["id"] for e in r["evidence"]],
                            classification=r["required_classification"],
                        )
                        for r in context["claims"]
                    ],
                )
            raise

    def _passage_assessment(self, passage: Any) -> dict[str, Any]:
        scope = f"{self.run_id}:{self.task_id}:{getattr(self, 'epoch', None) or 'base'}"
        progress = passage.provenance.get("processing_v2_by_scope", {}).get(scope, {})
        return dict(progress.get("assessment", passage.provenance.get("processing_assessment", {})))

    async def _reporting_records(self) -> tuple[list[dict[str, Any]], list[SourcePassage]]:
        async with self.engine.db.transaction() as session:
            claims = list(
                await session.scalars(
                    select(Claim)
                    .where(Claim.project_id == self.project_id, Claim.task_id == self.task_id)
                    .order_by(Claim.id)
                )
            )
            es = list(
                await session.scalars(
                    select(Evidence)
                    .where(Evidence.claim_id.in_([c.id for c in claims]))
                    .order_by(Evidence.id)
                )
            )
            source_ids = {e.source_id for e in es}
            sources = {
                s.id: s
                for s in await session.scalars(
                    select(Source).where(
                        Source.project_id == self.project_id, Source.id.in_(source_ids)
                    )
                )
            }
            passage_ids = {
                uuid.UUID(i) for receipt in self.documents.values() for i in receipt.passage_ids
            } | {e.passage_id for e in es if e.passage_id}
            passages = list(
                await session.scalars(
                    select(SourcePassage).where(
                        SourcePassage.project_id == self.project_id,
                        SourcePassage.id.in_(passage_ids),
                    )
                )
            )
            docs = {
                d.id: d
                for d in await session.scalars(
                    select(AcquisitionDocument).where(
                        AcquisitionDocument.project_id == self.project_id,
                        AcquisitionDocument.id.in_(
                            {p.acquisition_document_id for p in passages}
                            | {
                                uuid.UUID(r.document_id)
                                for r in self.documents.values()
                                if r.document_id
                            }
                        ),
                    )
                )
            }
            for source in await session.scalars(
                select(Source).where(
                    Source.project_id == self.project_id,
                    Source.id.in_([d.source_id for d in docs.values()]),
                )
            ):
                sources[source.id] = source
        availability = []
        authorities = {}
        for document in docs.values():
            doc_passages = [p for p in passages if p.acquisition_document_id == document.id]
            identity = document_authority(sources[document.source_id], document, doc_passages)
            authorities[document.id] = identity
            held = bool(
                document.provenance.get("policy_scope_hold")
                or identity["policy_scope_review_required"]
            )
            if held:
                # Detached projection only: preserve originals in restricted
                # history, never send held text to reporting/coverage models.
                for p in doc_passages:
                    p.provenance = {
                        **p.provenance,
                        "policy_scope_hold": {
                            "document_id": str(document.id),
                            "reason": identity.get(
                                "policy_scope_reason", "Reviewed permission scope requires review"
                            ),
                        },
                    }
            retained = sum(p.text is not None for p in doc_passages)
            withheld = sum(p.text is None for p in doc_passages)
            if not retained or withheld or held:
                availability.append(
                    {
                        "id": f"availability:{document.id}",
                        "record_type": "source_availability",
                        "document_id": str(document.id),
                        "source_url": sources[document.source_id].canonical_url,
                        "retained_passages": retained,
                        "withheld_passages": withheld,
                        "permission_held_passages": retained if held else 0,
                        "document_authorship": identity["document_authorship"],
                        "original_retained": bool(document.original_document_id),
                        "limitations": document.provenance.get("limitations", []),
                        "notice": "Unavailable text cannot support claims. Determine whether this creates a material requirement gap or adequate permitted alternative evidence exists.",
                    }
                )
        self.availability_inputs = availability
        by_passage = {p.id: p for p in passages}
        expected = list(self.config.scope.jurisdictions)
        rows = []
        for claim in claims:
            links = []
            for e in es:
                if e.claim_id != claim.id:
                    continue
                if not e.passage_id or e.passage_id not in by_passage:
                    raise ValueError("Research evidence references an unavailable retained passage")
                p = by_passage[e.passage_id]
                if p.text is None or digest(p.text) != p.content_hash:
                    raise ValueError(
                        "Withheld or altered evidence cannot enter assessment/reporting"
                    )
                document = docs[p.acquisition_document_id]
                permission = document.provenance.get("permission") or {}
                held = bool(p.provenance.get("policy_scope_hold"))
                if e.verification_status == "verified" and (
                    document.provenance.get("origin") == "imported"
                    or not permission.get("access")
                    or not permission.get("processing")
                    or permission.get("review_status") != "trusted"
                    or permission.get("authority") not in {"primary", "unknown"}
                    or held
                ):
                    raise ValueError(
                        "Verified evidence violates immutable original-source permission/provenance"
                    )
                source = sources[e.source_id]
                links.append(
                    {
                        "id": str(e.id),
                        "status": "ineligible" if held else e.verification_status,
                        "stance": e.stance,
                        "source_id": str(source.id),
                        "document_id": str(document.id),
                        "passage_id": str(p.id),
                        "source_url": source.canonical_url,
                        "source_title": source.title,
                        "authority": permission.get("authority", "unknown"),
                        "document_identity": authorities[document.id],
                        "permission_scope_hold": p.provenance.get("policy_scope_hold"),
                        "origin": document.provenance.get("origin"),
                        "independence_group": permission.get("independence_group"),
                        "quotation_allowed": bool(permission.get("quotation", False)) and not held,
                        "redistribution_allowed": bool(permission.get("redistribution", False)),
                        "verification": e.provenance.get("verification", {}),
                        "verification_target": e.provenance.get(
                            "verification_target", "empirical_claim"
                        ),
                        "independently_corroborated": e.provenance.get("verification", {}).get(
                            "independently_corroborated"
                        ),
                        "excerpt": None if held else e.excerpt,
                        "original": None if held else p.text,
                        "retention_basis": permission.get("permission_basis", "unresolved"),
                    }
                )
            row = {
                "id": str(claim.id),
                "text": claim.text,
                "kind": claim.kind,
                "status": claim.status,
                "jurisdiction": claim.jurisdiction,
                "time_period": claim.time_period,
                "units": claim.units,
                "denominator": claim.provenance.get("denominator"),
                "applicability_ids": applicability_ids(
                    claim.jurisdiction, expected, claim.provenance.get("applicable_jurisdictions")
                ),
                "validated_applicability_ids": claim.provenance.get(
                    "validated_applicable_jurisdictions", []
                ),
                "material": any(
                    self._passage_assessment(by_passage[e.passage_id]).get("material", True)
                    for e in es
                    if e.claim_id == claim.id and e.passage_id
                )
                if links
                else True,
                "requirement_ids": claim.provenance.get("requirement_ids", []),
                "evidence": links,
            }
            row["required_classification"] = classification(row, links)
            rows.append(row)
        return rows, passages

    @staticmethod
    def _compact_claim(row: dict[str, Any]) -> dict[str, Any]:
        return {
            **{k: v for k, v in row.items() if k != "evidence"},
            "evidence": [
                {k: v for k, v in e.items() if k not in {"original", "excerpt", "retention_basis"}}
                for e in row["evidence"]
            ],
        }

    async def _factual_review(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        reviews = []
        base_context = {
            "contract": "Review every supplied claim for factual scope, original support, dates, qualifications and contrary evidence. This compact projection includes independent-verifier verdicts, not substituted original text. Request inspect_evidence_ids whenever originals are needed. Missing evidence/retrieval failures are gaps, not contradictions. Research only; no commercial analysis.",
            "trusted_brief": self.inputs["brief"],
            "requirements": self.requirements,
        }
        groups = request_groups(
            [self._compact_claim(r) for r in rows], lambda group: {**base_context, "claims": group}
        )
        for group in groups:
            allowed = {r["id"]: r for r in group}
            evidence = {e["id"]: e for r in rows if r["id"] in allowed for e in r["evidence"]}

            def validate(
                value: FactualReview,
                allowed: dict[str, Any] = allowed,
                evidence: dict[str, Any] = evidence,
                group: list[dict[str, Any]] = group,
            ) -> None:
                if len(value.processed_claim_ids) != len(set(value.processed_claim_ids)) or set(
                    value.processed_claim_ids
                ) != set(allowed):
                    raise ValueError("Factual review omitted or invented claim IDs")
                if not set(value.inspect_evidence_ids) <= set(evidence):
                    raise ValueError("Factual review requests foreign evidence IDs")
                for pair in value.contradictions:
                    a, b = (
                        evidence.get(pair.supporting_evidence_id),
                        evidence.get(pair.opposing_evidence_id),
                    )
                    if (
                        not a
                        or not b
                        or a["status"] != "verified"
                        or b["status"] != "verified"
                        or a["stance"] != "supporting"
                        or b["stance"] != "opposing"
                    ):
                        raise ValueError(
                            "Contradiction requires verified supporting and opposing original evidence"
                        )
                    ca = next(
                        r["id"] for r in group if any(e["id"] == a["id"] for e in r["evidence"])
                    )
                    cb = next(
                        r["id"] for r in group if any(e["id"] == b["id"] for e in r["evidence"])
                    )
                    if ca != cb or a["origin"] == "imported" or b["origin"] == "imported":
                        raise ValueError(
                            "Contradiction references must concern the same claim and external originals"
                        )

            context = {**base_context, "claims": group}
            key = "v2:factual:" + digest(json.dumps(context, sort_keys=True))
            review = await self._safe_reporting_model(
                key, "critic", FactualReview, context, validate=validate
            )
            if review.inspect_evidence_ids:
                inspect_records = [
                    {
                        "id": i,
                        "original": evidence[i]["original"],
                        "excerpt": evidence[i]["excerpt"],
                        "status": evidence[i]["status"],
                        "stance": evidence[i]["stance"],
                    }
                    for i in review.inspect_evidence_ids
                ]
                additional = []
                for inspected in bounded_groups(inspect_records):
                    inspected_ids = {r["id"] for r in inspected}
                    claim_ids = {
                        r["id"]
                        for r in group
                        if any(e["id"] in inspected_ids for e in r["evidence"])
                    }
                    narrowed = [r for r in group if r["id"] in claim_ids]

                    def validate_inspection(
                        value: FactualReview,
                        narrowed: list[dict[str, Any]] = narrowed,
                        allowed: dict[str, Any] = allowed,
                        validate: Callable[[FactualReview], None] = validate,
                    ) -> None:
                        if (
                            set(value.processed_claim_ids) != {r["id"] for r in narrowed}
                            or value.inspect_evidence_ids
                        ):
                            raise ValueError(
                                "Original inspection must cover supplied claims without recursive inspection"
                            )
                        if value.contradictions:
                            validate(
                                FactualReview(
                                    **{**value.model_dump(), "processed_claim_ids": list(allowed)}
                                )
                            )

                    checked = await self._safe_reporting_model(
                        "v2:factual-original:" + digest(json.dumps(inspected, sort_keys=True)),
                        "critic",
                        FactualReview,
                        {
                            **context,
                            "contract": "Inspect these exact retained originals for the supplied claims. Return final factual review without recursive inspection requests. Preserve qualifications; no commercial recommendations.",
                            "claims": narrowed,
                            "originals": inspected,
                        },
                        validate=validate_inspection,
                    )
                    additional.append(
                        {
                            **checked.model_dump(mode="json"),
                            "requirement_ids": sorted(
                                {key for r in narrowed for key in r["requirement_ids"]}
                            ),
                        }
                    )
                reviews.extend(additional)
            reviews.append(
                {
                    **review.model_dump(mode="json"),
                    "requirement_ids": sorted({key for r in group for key in r["requirement_ids"]}),
                }
            )
        gaps = [ResearchGap.model_validate(g) for r in reviews for g in r["gaps"]]
        self.factual_critique = Critique(
            gaps=gaps[:30],
            contradictions=[c["text"] for r in reviews for c in r["contradictions"]][:20],
            followups=[],
            critical_blocker=any(r["critical_blocker"] for r in reviews),
            needs_human=any(r["needs_human"] for r in reviews),
            rationale=f"Compatibility projection {min(30, len(gaps))}/{len(gaps)} gaps; every complete group remains in acquisition_criticism_v2 and coverage",
        )
        await self.checkpoint("acquisition_criticism_v2", {"reviews": reviews})
        return reviews

    def _coverage_context(
        self,
        requirement_id: str,
        requirement: str,
        group: list[dict[str, Any]],
        evidence: dict[str, Any],
        final_merge: bool,
    ) -> dict[str, Any]:
        used = {
            i
            for item in group
            for i in item.get("evidence_ids", [e["id"] for e in item.get("evidence", [])])
        }
        return {
            "contract": "Evaluate the exact requirement using ALL supplied records. Prioritise unresolved material requirements; general accounting, register/navigation and securities background do not establish provider-specific permissions or applicability in other required jurisdictions. Identify targeted permitted-original followups for missing jurisdictions and provider-specific scope before accumulating more peripheral facts. Verified evidence must address scope, dates, jurisdiction and deliverables. An original_document_statement verifies only what its identified author/instrument states, not independent corroboration of attributed empirical facts or current authorisation. Hosting is not authorship. Final merges assess the union of contributions. Preserve unresolved material gaps and human-only questions. Missing/restricted evidence is not disproof. No business recommendation.",
            "trusted_brief": self.inputs["brief"],
            "requirement_id": requirement_id,
            "requirement": requirement,
            "inputs": group,
            "known_evidence": [
                {
                    "id": i,
                    "status": e["status"],
                    "stance": e["stance"],
                    "independence_group": e["independence_group"],
                    "verification_target": e.get("verification_target", "empirical_claim"),
                    "independently_corroborated": e.get("independently_corroborated"),
                }
                for i, e in evidence.items()
                if i in used
            ],
            "scope": self.config.scope.model_dump(),
            "final_merge": final_merge,
        }

    async def assess(self, pc: ProjectResearchConfig) -> dict[str, Any]:
        rows, passages = await self._reporting_records()
        counts = passage_accounting(passages, self.processed)
        critiques = (
            await self._factual_review(rows) if self.engine.config.workflow.research_only else []
        )
        assessments = []
        followups: list[SearchQuery] = []
        human: list[str] = []
        gaps = list(self.limit_gaps)
        for requirement_id, requirement in self.requirements.items():
            relevant = [r for r in rows if requirement_id in r["requirement_ids"]]
            evidence = {e["id"]: e for r in relevant for e in r["evidence"]}
            eligible = {i for i, e in evidence.items() if e["status"] == "verified"}
            inputs = [self._compact_claim(r) for r in relevant]
            inputs.extend(getattr(self, "availability_inputs", []))
            inputs.extend(
                {"id": digest(json.dumps(g, sort_keys=True)), "factual_criticism_gap": g}
                for review in critiques
                if requirement_id in review.get("requirement_ids", [])
                for g in review["gaps"]
            )

            def context_builder(
                group: list[dict[str, Any]],
                requirement_id: str = requirement_id,
                requirement: str = requirement,
                evidence: dict[str, Any] = evidence,
            ) -> dict[str, Any]:
                return self._coverage_context(requirement_id, requirement, group, evidence, False)

            groups = request_groups(inputs, context_builder) or [[]]
            layer: list[dict[str, Any]] = []
            stage = 0
            while groups:
                next_layer = []
                for group in groups:
                    ids = {r["id"] for r in group}

                    def validate(
                        value: CoverageReview,
                        ids: set[str] = ids,
                        requirement_id: str = requirement_id,
                        eligible: set[str] = eligible,
                        evidence: dict[str, Any] = evidence,
                    ) -> None:
                        if (
                            value.requirement_id != requirement_id
                            or len(value.covered_input_ids) != len(set(value.covered_input_ids))
                            or set(value.covered_input_ids) != ids
                        ):
                            raise ValueError(
                                "Coverage omitted, duplicated or invented input/requirement identifiers"
                            )
                        if not set(value.evidence_ids) <= (
                            eligible if value.satisfied else set(evidence)
                        ):
                            raise ValueError("Coverage cites unknown or ineligible evidence")
                        if value.satisfied and (value.gaps or value.human_questions):
                            raise ValueError(
                                "Coverage cannot be satisfied while declaring unresolved material gaps or human questions"
                            )
                        for query in value.followup_queries:
                            self.validate_query(query)

                    context = self._coverage_context(
                        requirement_id, requirement, group, evidence, len(groups) == 1
                    )
                    value = await self._safe_reporting_model(
                        f"v2:coverage:{requirement_id}:{stage}:"
                        + digest(json.dumps(context, sort_keys=True)),
                        "acquisition_coverage",
                        CoverageReview,
                        context,
                        validate=validate,
                    )
                    next_layer.append(
                        {
                            "id": digest(json.dumps(value.model_dump(mode="json"), sort_keys=True)),
                            **value.model_dump(mode="json"),
                        }
                    )
                layer = next_layer
                if len(layer) == 1:
                    break
                groups = request_groups(layer, context_builder)
                stage += 1
                if stage > 12:
                    raise ValueError(
                        "Coverage reduction did not converge; preserve unresolved requirement"
                    )
            final = layer[0]
            used = [evidence[i] for i in final["evidence_ids"] if i in eligible]
            supporting = [
                e for e in used if e["stance"] == "supporting" and e["origin"] != "imported"
            ]
            independence = {e["independence_group"] for e in supporting if e["independence_group"]}
            satisfied = bool(
                final["satisfied"]
                and len(independence) >= pc.evidence_policy.min_independent_sources
            )
            if not satisfied:
                gaps.append(
                    f"{requirement_id}: {final['rationale']}; independent supporting originals={len(independence)}"
                )
                gaps.extend(f"{requirement_id}: {g}" for g in final["gaps"])
            assessments.append(
                {
                    "requirement_id": requirement_id,
                    "satisfied": satisfied,
                    "evidence_ids": final["evidence_ids"],
                    "rationale": final["rationale"],
                    "human_investigation_required": bool(final["human_questions"]),
                }
            )
            human.extend(final["human_questions"])
            followups.extend(SearchQuery.model_validate(q) for q in final["followup_queries"])
        if counts["pending_available_passages"]:
            gaps.append(
                f"Available original passages still pending processing: {counts['pending_available_passages']}"
            )
        processed_rows = [
            p
            for p in passages
            if str(p.id) in self.processed
            and p.text is not None
            and p.provenance.get("origin") != "imported"
        ]
        languages = {
            lang
            for p in processed_rows
            if self._passage_assessment(p).get("material")
            for lang in self._passage_assessment(p).get("languages", [])
        }
        expected_languages = set(self.config.scope.languages)
        if self.config.require_language_coverage and (
            expected_languages - {q.language for q in self.queries.values()}
            or expected_languages - languages
        ):
            gaps.append(
                "Required multilingual search/material-original coverage remains incomplete"
            )
        expected_jurisdictions = set(self.config.scope.jurisdictions)
        applicable = {
            j
            for r in rows
            if any(e["status"] == "verified" for e in r["evidence"])
            for j in r["validated_applicability_ids"]
        }
        if self.config.require_jurisdiction_coverage and (
            expected_jurisdictions - applicable
            or expected_jurisdictions - {q.jurisdiction for q in self.queries.values()}
        ):
            gaps.append(
                "Required operational jurisdiction search/verified evidence coverage remains incomplete"
            )
        if pc.evidence_policy.investigate_disconfirmation and self.config.require_disconfirmation:
            for key in self.requirements:
                if not any(
                    q.intent == "disconfirm" and key in q.requirement_ids
                    for q in self.queries.values()
                ):
                    gaps.append(f"{key}: contrary evidence/alternative explanations not searched")
        for row in rows:
            if (
                row["kind"] == "direct"
                and row["status"] == "unsupported"
                and row.get("material", True)
            ):
                gaps.append(
                    f"Material factual claim remains unsupported: {row['id']} (requirements {', '.join(row['requirement_ids'])})"
                )
        for review in critiques:
            gaps.extend("Factual criticism: " + g["text"] for g in review["gaps"])
            if review["critical_blocker"]:
                gaps.append("Factual critical blocker: " + review["rationale"])
            if review["needs_human"]:
                human.append(review["rationale"])
        limitations = sorted({x for r in self.documents.values() for x in r.limitations})
        pending = sorted(
            {
                p.id
                for p in passages
                if p.text is not None
                and not p.provenance.get("policy_scope_hold")
                and str(p.id) not in self.processed
            },
            key=str,
        )
        value = {
            "complete": not gaps and all(a["satisfied"] for a in assessments) and not human,
            "stop_reason": "coverage_satisfied"
            if not gaps and all(a["satisfied"] for a in assessments) and not human
            else "human_validation_required"
            if human
            else "requirements_unresolved",
            "round": self.round,
            "requirements": assessments,
            "gaps": sorted(set(gaps)),
            "human_questions": sorted(set(human)),
            "followup_queries": [q.model_dump(mode="json") for q in followups],
            "additional_research_justified": bool(followups),
            "processing": counts,
            "unprocessed_passages": counts["pending_available_passages"],
            "pending_passage_ids": [str(i) for i in pending],
            "withheld_passages": counts["withheld_passages"],
            "retention_limitations": limitations,
            "unavailable_evidence_notice": "Withheld text was not processed and cannot support findings. Retention restrictions remain disclosed; final requirement judgments must identify material unavailable evidence or permitted alternatives.",
            "contradictions": [c for r in critiques for c in r["contradictions"]],
            "queries": [q.model_dump(mode="json") for q in self.queries.values()],
        }
        await self.checkpoint("acquisition_coverage", value)
        return value

    def _question_gap_key(self, requirement_id: str, value: str, text: str) -> str:
        suffix = value.split(":", 1)[-1] if ":" in value else value
        suffix = re.sub(r"[^a-z0-9-]+", "-", suffix.casefold()).strip("-")[:80]
        return f"{requirement_id}:{suffix or digest(text.casefold())[:16]}"

    @staticmethod
    def _question_terms(text: str) -> set[str]:
        stop = {
            "that",
            "this",
            "with",
            "from",
            "have",
            "which",
            "where",
            "evidence",
            "original",
            "requirement",
            "research",
            "source",
            "record",
            "public",
            "current",
            "independent",
        }
        return {t for t in re.findall(r"[^\W\d_]{3,}", text.casefold()) if t not in stop}

    def _question_selection(
        self,
        key: str,
        requirement: str,
        rows: list[dict[str, Any]],
        gap_leads: list[dict[str, Any]],
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, dict[str, Any]]]:
        terms = self._question_terms(requirement)
        relevant = [r for r in rows if key in r["requirement_ids"]]

        def score(row: dict[str, Any]) -> tuple[int, int, str]:
            semantic = len(
                terms
                & self._question_terms(
                    row["text"] + " " + " ".join(e.get("source_title", "") for e in row["evidence"])
                )
            )
            applicable = len(row.get("validated_applicability_ids", []))
            return semantic, applicable, row["id"]

        ranked = sorted(relevant, key=score, reverse=True)
        verified = [
            r
            for r in ranked
            if any(
                e["status"] == "verified"
                and e["stance"] == "supporting"
                and e["origin"] != "imported"
                and not e.get("policy_scope_hold")
                for e in r["evidence"]
            )
        ]
        provisional = [r for r in ranked if r not in verified]
        brief = self.inputs["brief"]
        context: dict[str, Any] = {
            "contract": "Answer this exact ORIGINAL research requirement, using only the supplied independently verified support as evidence. State a careful provisional answer and exact remaining questions. Regulatory/index/navigation background does not establish provider-specific authorisation, national applicability or willingness to partner. Original-document statements establish what their author/instrument says, not independent corroboration of empirical outcomes. Do not infer national applicability from EU legal origin. Supplied provisional claims and historical critic gaps are navigation leads, not evidence. The supplied selection is bounded, not an exhaustive review of the corpus; deferred material may require targeted validation. Return supporting evidence IDs separately; do not embed citation markup or URLs in the answer. For every material gap give a stable short key; retain previously known keys where the same gap persists. Only propose targeted permitted-original searches that address this requirement. Mark human-only questions explicitly. No business recommendation, commercial attractiveness assessment or legal approval.",
            "trusted_brief": brief,
            "requirement_id": key,
            "requirement": requirement,
            "scope": self.config.scope.model_dump(mode="json"),
            "support": [],
            "originals": {},
            "provisional_index": [],
            "prior_gap_leads": [],
        }
        selected_claims: list[str] = []
        eligible: dict[str, dict[str, Any]] = {}
        for row in verified:
            links = [
                e
                for e in row["evidence"]
                if e["status"] == "verified"
                and e["origin"] != "imported"
                and not e.get("policy_scope_hold")
            ]
            candidate = {
                "claim_id": row["id"],
                "text": row["text"],
                "jurisdiction": row["jurisdiction"],
                "applicable_jurisdictions": row.get("validated_applicability_ids", []),
                "time_period": row["time_period"],
                "evidence": [
                    {
                        k: e.get(k)
                        for k in [
                            "id",
                            "status",
                            "stance",
                            "source_id",
                            "document_id",
                            "passage_id",
                            "source_url",
                            "source_title",
                            "authority",
                            "independence_group",
                            "verification_target",
                            "independently_corroborated",
                            "verification",
                        ]
                    }
                    for e in links
                ],
            }
            tentative = {
                **context,
                "support": [*context["support"], candidate],
                "originals": {
                    **context["originals"],
                    **{
                        e["passage_id"]: {
                            "document_id": e["document_id"],
                            "source_id": e["source_id"],
                            "text": e["original"],
                        }
                        for e in links
                    },
                },
            }
            if len(json.dumps(tentative, ensure_ascii=False)) > 22500:
                continue
            context = tentative
            selected_claims.append(row["id"])
            eligible.update(
                {
                    e["id"]: {
                        **e,
                        "claim_id": row["id"],
                        "applicable_jurisdictions": row.get("validated_applicability_ids", []),
                    }
                    for e in links
                    if e["stance"] == "supporting"
                }
            )
            if len(selected_claims) >= 12:
                break
        for row in provisional:
            candidate = {
                "claim_id": row["id"],
                "text": row["text"]
                if not any(e.get("policy_scope_hold") for e in row["evidence"])
                else "Historical claim source currently held from processing; source content unavailable",
                "status": row["status"],
                "jurisdiction": row["jurisdiction"],
                "notice": "Provisional navigation only; not supporting evidence",
            }
            tentative = {**context, "provisional_index": [*context["provisional_index"], candidate]}
            if (
                len(json.dumps(tentative, ensure_ascii=False)) <= 24000
                and len(context["provisional_index"]) < 6
            ):
                context = tentative
        leads = [
            g for g in gap_leads if not g.get("requirement_id") or g.get("requirement_id") == key
        ]
        leads.sort(
            key=lambda g: len(terms & self._question_terms(str(g.get("text", g.get("gap", ""))))),
            reverse=True,
        )
        for gap in leads:
            candidate = {
                "key": gap.get("key"),
                "text": str(gap.get("text", gap.get("gap", ""))),
                "status": "unverified historical criticism lead",
            }
            tentative = {**context, "prior_gap_leads": [*context["prior_gap_leads"], candidate]}
            if (
                # Leave room for selection metadata and the evidence standard
                # added after whole-record packing; the SDK sees both too.
                len(json.dumps(tentative, ensure_ascii=False)) <= 24000
                and len(context["prior_gap_leads"]) < 8
            ):
                context = tentative
        index_claim_ids = {r["claim_id"] for r in context["provisional_index"]}
        manifest: dict[str, Any] = {
            "requirement_id": key,
            "selected_support_claim_ids": selected_claims,
            "selected_support_evidence_ids": sorted(eligible),
            "provisional_index_claim_ids": sorted(index_claim_ids),
            "deferred_claim_ids": sorted(
                {r["id"] for r in relevant} - set(selected_claims) - index_claim_ids
            ),
            "total_relevant_claims": len(relevant),
            "review_scope": "bounded question assessment, not exhaustive corpus validation",
        }
        context["selection"] = {
            "manifest_key": f"question-selection:{key}:{digest(json.dumps(manifest, sort_keys=True))}",
            "selected_support_claim_count": len(selected_claims),
            "provisional_index_count": len(index_claim_ids),
            "deferred_claim_count": len(manifest["deferred_claim_ids"]),
            "review_scope": manifest["review_scope"],
        }
        manifest["manifest_key"] = context["selection"]["manifest_key"]
        return context, manifest, eligible

    async def _previous_question_coverage(self) -> dict[str, Any]:
        previous = getattr(self, "question_coverage_progress", {})
        answers = {item["requirement_id"]: dict(item) for item in previous.get("requirements", [])}
        if set(self.requirements) <= answers.keys():
            return dict(previous)
        if not getattr(self.engine, "db", None):
            return dict(previous)
        async with self.engine.db.transaction() as session:
            artifacts = list(
                await session.scalars(
                    select(Artifact)
                    .where(
                        Artifact.project_id == self.project_id,
                        Artifact.run_id == self.run_id,
                        Artifact.task_id == self.task_id,
                        Artifact.kind.in_(
                            ["question_coverage_v2", "question_assessment_progress_v2"]
                        ),
                    )
                    .order_by(Artifact.created_at.desc(), Artifact.id.desc())
                )
            )
        for artifact in artifacts:
            payload = json.loads(
                self.engine.artifacts.read(
                    self.project_id, artifact.location, artifact.content_hash
                )
            )
            if payload.get("investigation_epoch") != getattr(self, "epoch", None):
                continue
            if not previous and payload.get("requirements"):
                previous = payload
            # Newest per-question answers win. A crash checkpoint can contain
            # only the first question; older complete coverage still supplies
            # the other original answers without rewriting any history.
            for item in payload.get("requirements", []):
                answers.setdefault(item["requirement_id"], dict(item))
            if set(self.requirements) <= answers.keys():
                break
        return (
            {
                **previous,
                "requirements": [answers[key] for key in self.requirements if key in answers],
            }
            if answers
            else dict(previous)
        )

    async def assess_questions(
        self,
        pc: ProjectResearchConfig,
        gap_leads: list[dict[str, Any]] | None = None,
        max_requests: int | None = None,
    ) -> dict[str, Any]:
        """Address original questions before optional criticism or another corpus sweep."""
        rows, passages = await self._reporting_records()
        counts = passage_accounting(passages, self.processed)
        previous = await self._previous_question_coverage()
        prior_answers = {
            a["requirement_id"]: a
            for a in previous.get("requirements", [])
            if a.get("provisional_answer")
        }
        current_support = {
            e["id"]: {
                **e,
                "claim_id": r["id"],
                "applicable_jurisdictions": r.get("validated_applicability_ids", []),
            }
            for r in rows
            for e in r["evidence"]
            if e["status"] == "verified"
            and e["stance"] == "supporting"
            and e["origin"] != "imported"
            and not e.get("policy_scope_hold")
        }
        assessments: list[dict[str, Any]] = []
        gaps: list[dict[str, Any]] = []
        queries: list[SearchQuery] = []
        requests = 0
        limited: str | None = None
        selection_manifests = []
        for key, requirement in self.requirements.items():
            context, manifest, eligible = self._question_selection(
                key, requirement, rows, gap_leads or []
            )
            context["evidence_standard"] = {
                "min_independent_original_sources": pc.evidence_policy.min_independent_sources,
                "require_original_sources": pc.evidence_policy.require_original_sources,
                "require_independent_validation": pc.evidence_policy.require_independent_validation,
            }
            await self.checkpoint("question_evidence_selection_v2", manifest)
            selection_manifests.append(manifest["manifest_key"])

            def validate(
                value: QuestionAssessment,
                key: str = key,
                eligible: dict[str, dict[str, Any]] = eligible,
            ) -> None:
                if value.requirement_id != key:
                    raise ValueError(f"requirement_id must equal {key}")
                if len(value.supporting_evidence_ids) != len(
                    set(value.supporting_evidence_ids)
                ) or not set(value.supporting_evidence_ids) <= set(eligible):
                    raise ValueError(
                        "Question answer cites unknown, provisional, withheld or opposing evidence as support"
                    )
                if value.state == "supported" and (not value.supporting_evidence_ids or value.gaps):
                    raise ValueError(
                        "Supported question requires verified support and no unresolved gaps"
                    )
                if re.search(r"\[(?:E|P):|https?://", value.provisional_answer, re.I):
                    raise ValueError(
                        "Answer text must omit free citation markup/URLs; application binds citations"
                    )
                for gap in value.gaps:
                    if ":" in gap.key and not gap.key.startswith(key + ":"):
                        raise ValueError("Gap key belongs to a different research requirement")
                for query in value.followup_queries:
                    self.validate_query(query)
                    if key not in query.requirement_ids:
                        raise ValueError("Follow-up query must address the assessed requirement")
                if value.followup_queries and not value.additional_research_justified:
                    raise ValueError(
                        "Follow-up queries require explicit material research justification"
                    )

            outcome: QuestionAssessment | None = None
            if limited is None and (max_requests is None or requests < max_requests):
                requests += 1
                try:
                    outcome = await self.model(
                        "qd:coverage:" + digest(json.dumps(context, sort_keys=True)),
                        "acquisition_coverage",
                        QuestionAssessment,
                        context,
                        validate=validate,
                    )
                except (BudgetExhausted, ExecutionDeadlineError) as error:
                    limited = f"{type(error).__name__}: {error}"
                except Exception as error:
                    if not recoverable_output_error(error):
                        raise
                    limited = None
                    outcome = QuestionAssessment(
                        requirement_id=key,
                        state="unresolved",
                        provisional_answer="The question assessment returned invalid output after bounded correction. Persisted evidence remains available; no answer is inferred.",
                        supporting_evidence_ids=[],
                        gaps=[
                            QuestionGap(
                                key="model-output-unresolved",
                                text="Bounded question-assessment correction attempts exhausted",
                                human_only=False,
                            )
                        ],
                        followup_queries=[],
                        additional_research_justified=False,
                    )
            elif limited is None:
                limited = "Question-assessment request ceiling reached"
            if outcome is None:
                outcome = QuestionAssessment(
                    requirement_id=key,
                    state="unresolved",
                    provisional_answer="This original question has not yet received a completed assessment. No factual answer or completion is inferred from background documents.",
                    supporting_evidence_ids=[],
                    gaps=[
                        QuestionGap(
                            key="assessment-deferred",
                            text=limited or "Assessment deferred",
                            human_only=False,
                        )
                    ],
                    followup_queries=[],
                    additional_research_justified=False,
                )
            item = outcome.model_dump(mode="json")
            prior = prior_answers.get(key)
            retaining_prior = bool(
                prior
                and (
                    limited is not None
                    or any(g.key == "model-output-unresolved" for g in outcome.gaps)
                )
            )
            if retaining_prior and prior:
                item = {
                    **prior,
                    "supporting_evidence_ids": [
                        i
                        for i in prior.get("supporting_evidence_ids", prior.get("evidence_ids", []))
                        if i in current_support
                    ],
                    "gaps": [dict(g) for g in prior.get("gaps", [])],
                    "assessment_status": "prior_answer_retained_pending_reassessment",
                    "reassessment_incomplete": True,
                    "prior_answer_retained": True,
                }
                item["gaps"].append(
                    {
                        "key": "reassessment-deferred",
                        "text": limited
                        or "Model-output correction exhausted; prior answer preserved without claiming reassessment",
                        "human_only": False,
                        "technical": True,
                    }
                )
                if not item["supporting_evidence_ids"] and item["state"] == "supported":
                    item["state"] = "partial"
                    item["gaps"].append(
                        {
                            "key": "prior-support-unavailable",
                            "text": "Previous answer support is no longer eligible under the current evidence/provenance checks",
                            "human_only": False,
                        }
                    )
            supporting = [current_support[i] for i in item["supporting_evidence_ids"]]
            independent = {
                e["independence_group"] for e in supporting if e.get("independence_group")
            }
            if (
                outcome.state == "supported"
                and len(independent) < pc.evidence_policy.min_independent_sources
            ):
                item["state"] = "partial"
                item["gaps"].append(
                    {
                        "key": "independent-source-coverage",
                        "text": f"Independent original-source groups={len(independent)}; required={pc.evidence_policy.min_independent_sources}",
                        "human_only": False,
                    }
                )
            item["gaps"] = [
                {
                    **g,
                    "requirement_id": key,
                    "key": self._question_gap_key(key, g["key"], g["text"]),
                }
                for g in item["gaps"]
            ]
            item.update(
                satisfied=item["state"] == "supported" and not retaining_prior,
                evidence_ids=item["supporting_evidence_ids"],
                rationale=item["provisional_answer"],
                requirement=requirement,
                human_investigation_required=any(g["human_only"] for g in item["gaps"]),
                selection_manifest=manifest["manifest_key"],
            )
            assessments.append(item)
            gaps.extend(item["gaps"])
            queries.extend(SearchQuery.model_validate(q) for q in item["followup_queries"])
            self.question_coverage_progress = {
                "complete": False,
                "requirements": list(assessments),
                "question_gaps": list(gaps),
                "assessment_requests": requests,
            }
            await self.checkpoint(
                "question_assessment_progress_v2", self.question_coverage_progress
            )
        global_gaps: list[str] = []
        expected_languages = set(self.config.scope.languages)
        processed_material = [
            p
            for p in passages
            if str(p.id) in self.processed
            and p.text is not None
            and not p.provenance.get("policy_scope_hold")
            and p.provenance.get("origin") != "imported"
            and self._passage_assessment(p).get("material")
        ]
        languages = {
            lang
            for p in processed_material
            for lang in self._passage_assessment(p).get("languages", [])
        }
        if self.config.require_language_coverage and (
            expected_languages - languages
            or expected_languages - {q.language for q in self.queries.values()}
        ):
            global_gaps.append(
                "Required multilingual search/material-original coverage remains incomplete"
            )
        used_ids = {i for a in assessments for i in a["supporting_evidence_ids"]}
        applicability = {
            j
            for row in rows
            if any(e["id"] in used_ids for e in row["evidence"])
            for j in row["validated_applicability_ids"]
        }
        expected_jurisdictions = set(self.config.scope.jurisdictions)
        if self.config.require_jurisdiction_coverage and (
            expected_jurisdictions - applicability
            or expected_jurisdictions - {q.jurisdiction for q in self.queries.values()}
        ):
            global_gaps.append(
                "Required operational jurisdiction evidence/search coverage remains incomplete"
            )
        if pc.evidence_policy.investigate_disconfirmation and self.config.require_disconfirmation:
            for key in self.requirements:
                if not any(
                    q.intent == "disconfirm" and key in q.requirement_ids
                    for q in self.queries.values()
                ):
                    global_gaps.append(
                        f"{key}: contrary evidence/alternative explanations not searched"
                    )
        complete = all(a["satisfied"] for a in assessments) and not global_gaps and limited is None
        coverage: dict[str, Any] = {
            "complete": complete,
            "stop_reason": "coverage_satisfied"
            if complete
            else "coverage_stage_budget_exhausted"
            if limited
            else "human_validation_required"
            if any(g["human_only"] for g in gaps)
            else "requirements_unresolved",
            "requirements": assessments,
            "question_gaps": gaps,
            "gaps": [g["text"] for g in gaps] + global_gaps,
            "human_questions": [g["text"] for g in gaps if g["human_only"]],
            "followup_queries": [q.model_dump(mode="json") for q in queries],
            "additional_research_justified": any(
                a["additional_research_justified"] for a in assessments
            ),
            "assessment_requests": requests,
            "assessment_scope": "Question-driven bounded assessment; deferred corpus records are not declared reviewed or immaterial",
            "selection_manifests": selection_manifests,
            "processing": counts,
            "unprocessed_passages": counts["pending_available_passages"],
            "withheld_passages": counts["withheld_passages"],
            "deferred_corpus": {
                "pending_passage_ids": sorted(
                    str(p.id)
                    for p in passages
                    if p.text is not None
                    and not p.provenance.get("policy_scope_hold")
                    and str(p.id) not in self.processed
                ),
                "claim_count": len(rows),
                "not_exhaustively_reviewed": True,
            },
            "round": self.round,
        }
        self.question_coverage_progress = coverage
        await self.checkpoint("question_coverage_v2", coverage)
        return coverage

    async def render_answer_report(
        self, coverage: dict[str, Any], stop_reason: str | None = None
    ) -> str:
        """Free deterministic answer report, followed by every persisted finding/link."""
        rows, passages = await self._reporting_records()
        by_requirement = {r["requirement_id"]: r for r in coverage.get("requirements", [])}
        title = (
            "QUESTION REQUIREMENTS SUPPORTED"
            if coverage.get("complete")
            else "PARTIAL QUESTION-DRIVEN INVESTIGATION"
        )
        lines = [
            f"# {title}",
            "",
            "Research only. Provisional public-source assessment; no business recommendation, legal approval or human decision is approved.",
            "",
            "This is a bounded question-driven assessment, not an exhaustive review of all retained material. Deferred findings and passages remain available.",
            "",
            f"Stop reason: `{stop_reason or coverage.get('stop_reason', 'requirements_unresolved')}`.",
            "",
        ]
        for key, requirement in self.requirements.items():
            item = by_requirement.get(key, {})
            lines.extend(
                [
                    f"## {markdown_text(key)} — {markdown_text(requirement)}",
                    "",
                    f"State: **{item.get('state', 'unresolved')}**."
                    + (
                        " Prior answer retained; subsequent evidence has not received a completed reassessment."
                        if item.get("prior_answer_retained")
                        else ""
                    ),
                    "",
                    "**Provisional answer:** "
                    + markdown_text(
                        item.get(
                            "provisional_answer",
                            "No completed assessment is available; this question remains unresolved.",
                        )
                    ),
                    "",
                ]
            )
            ids = item.get("supporting_evidence_ids", item.get("evidence_ids", []))
            lines.append(
                "Verified support: "
                + (" ".join(f"[E:{i}]" for i in ids) or "None established for this answer.")
            )
            for gap in item.get("gaps", []):
                lines.append(
                    f"- Unresolved `{gap['key']}`: {markdown_text(gap['text'])}"
                    + (" **Human validation required.**" if gap.get("human_only") else "")
                )
            lines.append("")
        lines.extend(
            [
                "## Complete persisted findings appendix",
                "",
                self._render(
                    rows,
                    {**coverage, "processing": passage_accounting(passages, self.processed)},
                    [],
                ),
            ]
        )
        return "\n".join(lines)

    async def review_material_conclusions(
        self, coverage: dict[str, Any], max_groups: int = 1, max_originals: int = 4
    ) -> dict[str, Any]:
        """Optional bounded challenge of answer-bearing evidence, never a corpus sweep."""
        if max_groups <= 0:
            return {
                "status": "deferred",
                "reason": "Optional criticism not allocated",
                "paid_requests": 0,
            }
        rows, _ = await self._reporting_records()
        selected = {
            i
            for a in coverage.get("requirements", [])
            for i in a.get("supporting_evidence_ids", a.get("evidence_ids", []))
        }
        material = [
            {
                **r,
                "evidence": [
                    e
                    for e in r["evidence"]
                    if e["id"] in selected
                    or (e["status"] == "verified" and e["stance"] == "opposing")
                ],
            }
            for r in rows
            if any(e["id"] in selected for e in r["evidence"])
        ]
        if not material:
            return {
                "status": "deferred",
                "reason": "No answer-bearing verified evidence selected",
                "paid_requests": 0,
            }
        base = {
            "contract": "Optional factual challenge of these material question conclusions only. No whole-corpus review and no commercial recommendation. Check scope, dates, authorship and support. Supplied prior criticism is provisional. Exact originals supplied are the bounded inspection allowance; identify further needed originals as unresolved IDs, never request recursive paid inspections. Contradictions require verified support and opposition for the same claim.",
            "requirements": self.requirements,
            "answers": [
                {
                    "requirement_id": a["requirement_id"],
                    "provisional_answer": a.get("provisional_answer"),
                    "evidence_ids": a.get("supporting_evidence_ids", []),
                }
                for a in coverage.get("requirements", [])
            ],
        }
        groups = request_groups(
            [self._compact_claim(r) for r in material],
            lambda g: {**base, "claims": g},
            max_chars=30000,
        )
        results: list[dict[str, Any]] = []
        for group in groups[:max_groups]:
            links = {
                e["id"]: {**e, "claim_id": r["id"]}
                for r in material
                if r["id"] in {c["id"] for c in group}
                for e in r["evidence"]
            }
            originals: list[dict[str, Any]] = []
            seen_passages: set[str] = set()
            seen_sources: set[str] = set()
            for e in links.values():
                if e["passage_id"] in seen_passages or (
                    len(seen_sources) >= max_originals and e["source_id"] not in seen_sources
                ):
                    continue
                if len(originals) >= max_originals:
                    break
                originals.append(
                    {
                        "evidence_id": e["id"],
                        "passage_id": e["passage_id"],
                        "source_id": e["source_id"],
                        "text": e["original"],
                    }
                )
                seen_passages.add(e["passage_id"])
                seen_sources.add(e["source_id"])
            context = {
                **base,
                "claims": group,
                "originals": originals,
                "deferred_original_count": len({e["passage_id"] for e in links.values()})
                - len(originals),
            }
            allowed = {r["id"] for r in group}

            def validate(
                value: FactualReview, allowed: set[str] = allowed, links: dict[str, Any] = links
            ) -> None:
                if set(value.processed_claim_ids) != allowed or len(
                    value.processed_claim_ids
                ) != len(allowed):
                    raise ValueError("Material conclusion review omitted or invented claim IDs")
                if not set(value.inspect_evidence_ids) <= set(links):
                    raise ValueError("Material conclusion review requests unknown evidence")
                for pair in value.contradictions:
                    a, b = (
                        links.get(pair.supporting_evidence_id),
                        links.get(pair.opposing_evidence_id),
                    )
                    if (
                        not a
                        or not b
                        or a["status"] != "verified"
                        or b["status"] != "verified"
                        or a["stance"] != "supporting"
                        or b["stance"] != "opposing"
                        or a["claim_id"] != b["claim_id"]
                        or a["origin"] == "imported"
                        or b["origin"] == "imported"
                    ):
                        raise ValueError(
                            "Conflict requires verified supporting and opposing original evidence"
                        )

            try:
                value = await self.model(
                    "qd:criticism:" + digest(json.dumps(context, sort_keys=True)),
                    "critic",
                    FactualReview,
                    context,
                    validate=validate,
                )
            except (BudgetExhausted, ExecutionDeadlineError) as error:
                result = {
                    "status": "deferred",
                    "reason": str(error),
                    "completed_groups": len(results),
                    "unreviewed_groups": len(groups) - len(results),
                    "reviews": results,
                }
                await self.checkpoint("question_material_criticism_v2", result)
                return result
            except Exception as error:
                if not recoverable_output_error(error):
                    raise
                results.append(
                    {
                        "status": "output_unresolved",
                        "claim_ids": sorted(allowed),
                        "reason": "Optional factual review correction attempts exhausted",
                    }
                )
                continue
            results.append(
                {
                    "status": "reviewed",
                    **value.model_dump(mode="json"),
                    "originals_supplied": [r["passage_id"] for r in originals],
                    "original_inspections_deferred": value.inspect_evidence_ids,
                }
            )
        result = {
            "status": "reviewed"
            if len(results) == len(groups)
            and all(
                r.get("status") == "reviewed" and not r.get("original_inspections_deferred")
                for r in results
            )
            else "partial",
            "gaps": [g for r in results for g in r.get("gaps", [])],
            "critical_blocker": any(r.get("critical_blocker", False) for r in results),
            "needs_human": any(r.get("needs_human", False) for r in results),
            "reviews": results,
            "completed_groups": len(results),
            "unreviewed_groups": max(0, len(groups) - len(results)),
            "no_recursive_inspections": True,
        }
        await self.checkpoint("question_material_criticism_v2", result)
        return result

    async def synthesis(self, coverage: dict[str, Any]) -> str:
        rows, _ = await self._reporting_records()
        sections = []
        report_base = {
            "contract": "Organise every supplied persisted claim exactly once using claim IDs, ALL evidence IDs and exact required_classification. Application code renders claim text/citations; no new factual assertions or business recommendations.",
            "requirements": self.requirements,
        }
        for index, group in enumerate(
            request_groups(
                [self._compact_claim(r) for r in rows],
                lambda group: {**report_base, "claims": group},
            )
        ):
            context = {**report_base, "claims": group}

            def validate_section(value: ReportSection, group: list[dict[str, Any]] = group) -> None:
                validate_report_section(value, group)

            try:
                section = await self._safe_reporting_model(
                    "v2:report:" + digest(json.dumps(context, sort_keys=True)),
                    "acquisition_writer",
                    ReportSection,
                    context,
                    validate=validate_section,
                )
            except (BudgetExhausted, ExecutionDeadlineError):
                coverage["complete"] = False
                coverage["stop_reason"] = "report_resource_limit"
                coverage["gaps"] = [
                    *coverage.get("gaps", []),
                    "Paid report layout stopped at resource ceiling; deterministic complete findings register retained",
                ]
                return await self.partial_report(coverage, "report_resource_limit")
            sections.append(
                {
                    "index": index + 1,
                    "title": section.title,
                    "claim_ids": [s.claim_id for s in section.statements],
                }
            )
        return self._render(rows, coverage, sections)

    async def partial_report(
        self, coverage: dict[str, Any], stop_reason: str = "processing_incomplete"
    ) -> str:
        rows, passages = await self._reporting_records()
        coverage = {
            **coverage,
            "complete": False,
            "stop_reason": stop_reason,
            "processing": passage_accounting(passages, self.processed),
            "requirements": coverage.get("requirements")
            or [
                {
                    "requirement_id": key,
                    "satisfied": False,
                    "rationale": "Coverage assessment not completed; no completeness inferred",
                    "evidence_ids": [],
                }
                for key in self.requirements
            ],
        }
        return self._render(rows, coverage, [])

    def _render(
        self, rows: list[dict[str, Any]], coverage: dict[str, Any], sections: list[dict[str, Any]]
    ) -> str:
        title = (
            "COMPLETE EVIDENCE COVERAGE" if coverage.get("complete") else "PARTIAL INVESTIGATION"
        )
        lines = [
            f"# {title}",
            "",
            f"Run: `{self.run_id}`; task: `{self.task_id}`.",
            "",
            "Research only. No business recommendation or human decision is approved by this report.",
            "",
            "## Research requirements",
            "",
        ]
        statuses = {a["requirement_id"]: a for a in coverage.get("requirements", [])}
        for key, text in self.requirements.items():
            a = statuses.get(key, {})
            lines.append(
                f"- **{key} — {'satisfied' if a.get('satisfied') else 'unresolved'}:** {text}"
            )
            lines.append(
                "  " + a.get("rationale", "Assessment unavailable; requirement remains unresolved.")
            )
        lines.extend(
            [
                "",
                "## Processing and unresolved coverage",
                "",
                "```json",
                json.dumps(
                    {
                        k: v
                        for k, v in coverage.items()
                        if k
                        not in {
                            "queries",
                            "followup_queries",
                            "pending_passage_ids",
                            "processed_passage_ids",
                        }
                    },
                    ensure_ascii=False,
                    indent=2,
                    default=str,
                ),
                "```",
                "",
            ]
        )
        by_id = {r["id"]: r for r in rows}
        ordered = [i for s in sections for i in s["claim_ids"]]
        ordered.extend(i for i in by_id if i not in set(ordered))
        # Headings are application-authored. A model-generated title cannot smuggle
        # an uncited factual assertion into the report outside statement validation.
        section_starts = {s["claim_ids"][0]: s["index"] for s in sections if s["claim_ids"]}
        lines.extend(["## Persisted factual findings", ""])
        for i in ordered:
            claim = by_id[i]
            if i in section_starts:
                lines.extend(["", f"### Findings group {section_starts[i]}", ""])
            cites = " ".join(f"[E:{e['id']}]" for e in claim["evidence"])
            lines.append(
                f"- **{claim['required_classification']}** — {markdown_text(claim['text'])} {cites}"
            )
            lines.append(
                f"  Claim `{claim['id']}`; requirements: {', '.join(claim['requirement_ids']) or 'not assigned'}; jurisdiction: {claim['jurisdiction'] or 'unresolved'}; period: {claim['time_period'] or 'unresolved'}."
            )
        if not rows:
            lines.append("No extracted claims are available. No factual verification is inferred.")
        lines.extend(["", "## Persistent evidence register", ""])
        for claim in rows:
            for e in claim["evidence"]:
                lines.append(
                    f"- [E:{e['id']}] {e['status']}, {e['stance']}; target: {e.get('verification_target', 'empirical_claim')}; claim `{claim['id']}`, source `{e['source_id']}`, document `{e['document_id']}`, passage `{e['passage_id']}`; [{markdown_text(e['source_title'] or e['source_url'])}]({e['source_url']}). Quotation permitted: {e['quotation_allowed']}; redistribution: {e['redistribution_allowed']}. Basis: {markdown_text(e['retention_basis'])}."
                )
                if e.get("verification_target") == "original_document_statement":
                    lines.append(
                        "  Verification concerns this original's attributed statement, date and scope; independent corroboration of an attributed empirical fact is not established."
                    )
                if e.get("permission_scope_hold"):
                    lines.append(
                        "  Restricted historical record: document-specific rights review required; original text is excluded from further processing and support."
                    )
        return "\n".join(lines) + "\n"
