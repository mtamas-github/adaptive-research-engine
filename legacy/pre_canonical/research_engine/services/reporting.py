"""Generic evidence-linked exports from persisted records, requiring no model call."""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import select, text

from research_engine.db import models as m
from research_engine.db.session import Database

EXPORTS: dict[str, Any] = {
    "investigation_plans": m.InvestigationPlan,
    "research_assessments": m.ResearchAssessment,
    "task_revisions": m.TaskRevision,
    "task_domains": m.ResearchTaskDomain,
    "project_documents": m.ProjectDocument,
    "document_revisions": m.DocumentRevision,
    "documentation_events": m.DocumentationEvent,
    "objectives": m.ResearchObjective,
    "domains": m.ResearchDomain,
    "questions": m.ResearchQuestion,
    "tasks": m.ResearchTask,
    "task_dependencies": m.ResearchTaskDependency,
    "runs": m.ResearchRun,
    "execution_history": m.AgentExecution,
    "sources": m.Source,
    "acquisition_documents": m.AcquisitionDocument,
    "source_passages": m.SourcePassage,
    "documents": m.SourceDocument,
    "evidence": m.Evidence,
    "claims": m.Claim,
    "findings": m.Finding,
    "assumptions": m.Assumption,
    "contradictions": m.Contradiction,
    "risks": m.Risk,
    "opportunities": m.Opportunity,
    "decisions": m.Decision,
    "decision_evidence": m.DecisionEvidence,
    "reviews": m.HumanReview,
    "budgets": m.ResearchBudget,
    "usage": m.UsageRecord,
    "accounting_adjustments": m.AccountingAdjustment,
    "artifacts": m.Artifact,
    "audit_events": m.AuditEvent,
}


def json_value(value: Any) -> Any:
    if isinstance(value, (uuid.UUID, datetime, Decimal, Path)):
        return str(value)
    return value


def row_dict(record: Any) -> dict[str, Any]:
    return {
        column.name: json_value(getattr(record, column.name)) for column in record.__table__.columns
    }


async def project_snapshot(
    database: Database, project_id: uuid.UUID, *, include_documentation: bool = True
) -> dict[str, Any]:
    async with database.transaction() as session:
        await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))
        project = await session.get(m.ResearchProject, project_id)
        if project is None:
            raise ValueError("Unknown project")
        data: dict[str, Any] = {"project": row_dict(project)}
        for key, model in EXPORTS.items():
            if not include_documentation and key in {
                "project_documents",
                "document_revisions",
                "documentation_events",
            }:
                continue
            if key == "accounting_adjustments" and not await session.scalar(
                text("SELECT to_regclass('research.accounting_adjustments') IS NOT NULL")
            ):
                data[key] = []
                continue
            rows = await session.scalars(
                select(model)
                .where(model.project_id == project_id)
                .order_by(model.created_at, model.id)
            )
            data[key] = [row_dict(row) for row in rows]
        from research_engine.services.accounting import financial_summary

        data["financial_summary"] = await financial_summary(session, project_id)
        data["unresolved_questions"] = [
            q
            for q in data["questions"]
            if q["status"] not in {"addressed", "deferred", "cancelled", "superseded"}
        ]
        data["cost_summary"] = {
            kind: str(sum(Decimal(u["cost"]) for u in data["usage"] if u["cost_kind"] == kind))
            for kind in ("estimated", "reported")
        }
        data["cost_summary"]["accounting_basis"] = (
            "Gross original ledger charges; use financial_summary for effective expenses, exposure and revisions"
        )
        # Successful operation receipts plus archived failed receipts count each call once,
        # even when an outer workflow retry overwrites an AgentExecution's current status.
        successful_actual = sum(
            Decimal(
                str(
                    e["provenance"].get("actual_known_cost")
                    or e["provenance"].get("actual_cost")
                    or 0
                )
            )
            for e in data["execution_history"]
            if e["status"] == "completed"
        )
        failed_actual = sum(
            Decimal(
                str(
                    e["details"]["usage"].get("actual_known_cost")
                    or e["details"]["usage"].get("actual_cost")
                    or 0
                )
            )
            for e in data["audit_events"]
            if e["event"] == "agent_failed_usage"
        )
        data["cost_summary"]["actual_provider_reported_components"] = str(
            successful_actual + failed_actual
        )
        data["cost_summary"]["budget_accounted_total"] = str(
            sum(Decimal(u["cost"]) for u in data["usage"])
        )
        return data


def markdown_report(data: dict[str, Any]) -> str:
    lines = [
        f"# {data['project']['name']}",
        "",
        data["project"]["description"],
        "",
        "## Decision memo",
        "",
    ]
    for decision in data["decisions"]:
        links = [
            e["evidence_id"]
            for e in data["decision_evidence"]
            if e["decision_id"] == decision["id"]
        ]
        lines.extend(
            [
                f"- {decision['logical_key']} v{decision['version']} ({decision['status']}): {decision['recommendation']}",
                "  Evidence: " + ", ".join(f"[E:{key}](#evidence-{key})" for key in links),
            ]
        )
    if not data["decisions"]:
        lines.append("No strategic decisions proposed. Human validation remains required.")
    for key in (
        "findings",
        "claims",
        "contradictions",
        "assumptions",
        "risks",
        "opportunities",
        "unresolved_questions",
        "tasks",
        "runs",
        "reviews",
        "budgets",
        "usage",
        "execution_history",
        "task_dependencies",
    ):
        lines.extend(["", f"## {key.replace('_', ' ').title()}", ""])
        for record in data[key]:
            description = (
                record.get("text")
                or record.get("reason")
                or record.get("operation_key")
                or record.get("scope")
                or record["id"]
            )
            lines.append(f"- `{record['id']}` ({record.get('status', '')}): {description}")
            if record.get("claim_id"):
                refs = [e["id"] for e in data["evidence"] if e["claim_id"] == record["claim_id"]]
                lines.append(
                    "  Evidence: " + ", ".join(f"[E:{eid}](#evidence-{eid})" for eid in refs)
                )
            if record.get("details"):
                lines.append("  Details: " + json.dumps(record["details"], default=json_value))
    if data.get("project_documents"):
        lines.extend(["", "## Documentation register", ""])
        for document in data["project_documents"]:
            revisions = [
                r for r in data["document_revisions"] if r["document_id"] == document["id"]
            ]
            if revisions:
                current = max(revisions, key=lambda r: r["revision"])
                lines.append(
                    f"- `{document['id']}` {document['document_type']} / {document['scope_key']}: revision {current['revision']}, {current['title']}; Markdown artifact `{current['markdown_artifact_id']}`, JSON artifact `{current['json_artifact_id']}`"
                )
    lines.extend(["", "## Evidence register", ""])
    for evidence in data["evidence"]:
        lines.extend(
            [
                f'<a id="evidence-{evidence["id"]}"></a>',
                f"- **E:{evidence['id']}** [{evidence['stance']}; {evidence['verification_status']}] Claim `{evidence['claim_id']}`, source `{evidence['source_id']}`, {evidence['locator']}",
                f"  > {evidence['excerpt']}",
            ]
        )
    lines.extend(["", "## Sources", ""])
    for source in data["sources"]:
        lines.append(
            f"- `{source['id']}` [{source['title'] or source['canonical_url']}]({source['canonical_url']}) ({source['retrieval_status']}); hash `{source['content_hash']}`"
        )
    lines.extend(
        [
            "",
            "## Cost summary",
            "",
            json.dumps(data["cost_summary"]),
            json.dumps({k: v for k, v in data["financial_summary"].items() if k != "entries"}),
            "",
            "Estimated costs and reported costs are separate. Unresolved or inaccessible evidence remains unresolved.",
            "",
        ]
    )
    return "\n".join(lines)


def publication_snapshot(data: dict[str, Any], *, redistribution: bool = False) -> dict[str, Any]:
    """Keep internal evidence intact; omit unlicensed original text from publications."""
    import copy

    result = copy.deepcopy(data)
    policies = {
        d["id"]: d.get("provenance", {}).get("permission")
        for d in result.get("acquisition_documents", [])
    }

    def permitted(policy: Any) -> bool:
        return policy is None or (
            policy.get("quotation", True)
            and (not redistribution or policy.get("redistribution", False))
        )

    for passage in result.get("source_passages", []):
        if not permitted(policies.get(passage["acquisition_document_id"])):
            passage["text"] = None
    for evidence in result.get("evidence", []):
        policy = policies.get(evidence.get("provenance", {}).get("acquisition_document_id"))
        if not permitted(policy):
            evidence["excerpt"] = "[Original passage withheld by publication policy]"
    if redistribution:
        # Native operation outputs can contain private original passages. Keep
        # billing/identifiers, not embedded source/extraction content, in exports.
        for execution in result.get("execution_history", []):
            execution["output"] = {
                "withheld": "Operation output is internal; inspect authorized research export"
            }
        for source in result.get("sources", []):
            source["document_location"] = None
        for document in result.get("documents", []):
            document["location"] = (
                "[Internal original; redistribution requires source-specific clearance]"
            )
        for artifact in result.get("artifacts", []):
            artifact["location"] = "[Internal artifact; redistribution requires content review]"
    return result


async def export_project(
    database: Database,
    project_id: uuid.UUID,
    output: Path,
    format: str,
    *,
    redistribution: bool = False,
) -> None:
    data = publication_snapshot(
        await project_snapshot(database, project_id), redistribution=redistribution
    )
    content = (
        json.dumps(data, indent=2, ensure_ascii=False, default=json_value)
        if format == "json"
        else markdown_report(data)
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    await asyncio.to_thread(output.write_text, content)
