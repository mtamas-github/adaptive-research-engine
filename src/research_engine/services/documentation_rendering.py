"""Pure, extractive document views over persisted records; no model or retrieval calls."""

from __future__ import annotations

import hashlib
import html
import json
import re
from importlib.resources import files
from typing import Any

from jinja2 import StrictUndefined
from jinja2.sandbox import ImmutableSandboxedEnvironment

from research_engine.documentation_config import DocumentType

LABELS = {
    "objective_progress": "Objective progress and acceptance criteria",
    "research_gaps": "Research gaps and evidence assessments",
    "investigation_strategy": "Versioned investigation strategy",
    "verified_facts": "Verified facts (automated source assessment)",
    "inferences": "Inferences and conditional findings",
    "unsupported_claims": "Unverified or disputed assertions",
    "assumptions": "Assumptions",
    "recommendations": "Recommendations (not human-approved decisions)",
    "contradictions": "Contradictions and opposing evidence",
    "approved_decisions": "Approved human decisions",
    "decision_history": "Historical, rejected and superseded decisions",
    "risks": "Risks",
    "opportunities": "Opportunities",
    "open_questions": "Unresolved questions",
    "investigation": "Investigation and completion criteria",
    "execution": "Execution and expenditure",
    "milestones": "Research milestones and stopping conditions",
}


def digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def markdown_text(value: Any) -> str:
    text = html.escape(str(value), quote=False).replace("\n", " ")
    return re.sub(r"([\\`*_{}\[\]()#+!>|])", r"\\\1", text)


class DocumentSandbox(ImmutableSandboxedEnvironment):
    def is_safe_callable(self, obj: Any) -> bool:
        return False


def template_environment() -> DocumentSandbox:
    env = DocumentSandbox(undefined=StrictUndefined, autoescape=False, keep_trailing_newline=True)
    env.globals.clear()
    env.filters["md"] = markdown_text
    return env


def template_text(templates: dict[str, str], name: str) -> str:
    if name in templates:
        return templates[name]
    if name != "standard":
        raise ValueError("Unknown document template")
    return (
        files("research_engine")
        .joinpath("templates", "documentation", "standard.md.j2")
        .read_text()
    )


def semantic_record(row: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value
        for key, value in row.items()
        if key not in {"created_at", "updated_at", "retrieved_at"}
    }


def build_document_context(
    data: dict[str, Any], definition: DocumentType, scope_id: str | None
) -> tuple[dict[str, Any], dict[str, str]]:
    """Expose only selected sections and their citation closure to the template."""
    task_by_id = {t["id"]: t for t in data["tasks"]}
    domains = {d["id"]: d for d in data["domains"]}
    if definition.level == "investigation":
        task = task_by_id[scope_id]
        scope_tasks = {task["id"]}
        scope = {"level": definition.level, "id": task["id"], "name": task["text"]}
    elif definition.level == "domain":
        domain = domains[scope_id]
        scope_tasks = {
            link["task_id"] for link in data["task_domains"] if link["domain_id"] == scope_id
        }
        scope = {"level": definition.level, "id": domain["id"], "name": domain["name"]}
    else:
        selected_domains = {
            key for key, row in domains.items() if row["name"] in definition.domains
        }
        scope_tasks = (
            {
                link["task_id"]
                for link in data["task_domains"]
                if link["domain_id"] in selected_domains
            }
            if definition.domains
            else set(task_by_id)
        )
        scope = {
            "level": definition.level,
            "id": data["project"]["id"],
            "name": data["project"]["name"],
        }
    completed = {key for key in scope_tasks if task_by_id[key]["status"] == "completed"}
    claims = {c["id"]: c for c in data["claims"]}
    sources = {s["id"]: s for s in data["sources"]}
    source_documents = {d["id"]: d for d in data["documents"]}
    evidence = {e["id"]: e for e in data["evidence"]}
    claim_ids = {c["id"] for c in data["claims"] if c["task_id"] in completed}
    base_evidence = {e["id"] for e in evidence.values() if e["claim_id"] in claim_ids}
    decision_ids = {
        task_by_id[t]["decision_id"] for t in scope_tasks if task_by_id[t].get("decision_id")
    }
    decision_ids.update(
        link["decision_id"]
        for link in data["decision_evidence"]
        if link["evidence_id"] in base_evidence
    )
    decision_ids.update(
        d["id"] for d in data["decisions"] if d.get("provenance", {}).get("task_id") in completed
    )
    if definition.level == "strategic" and not definition.domains:
        decision_ids = {d["id"] for d in data["decisions"]}
    keys = {d["logical_key"] for d in data["decisions"] if d["id"] in decision_ids}
    selected_decisions = [d for d in data["decisions"] if d["logical_key"] in keys]
    sections: dict[str, list[dict[str, Any]]] = {key: [] for key in definition.sections}
    dependencies: dict[str, str] = {}
    referenced: set[str] = set()

    def depend(kind: str, row: dict[str, Any]) -> None:
        dependencies[f"{kind}:{row['id']}"] = digest(semantic_record(row))

    def entry(
        section: str,
        kind: str,
        row: dict[str, Any],
        text: str,
        refs: list[str] | None = None,
        note: str = "",
        status: str | None = None,
    ) -> None:
        if section not in sections:
            return
        refs = sorted(set(refs or []))
        if set(refs) - set(evidence):
            raise ValueError("Document references missing or cross-project evidence")
        referenced.update(refs)
        depend(kind, row)
        sections[section].append(
            {
                "id": row["id"],
                "kind": kind,
                "raw_text": text,
                "text": markdown_text(text),
                "status": markdown_text(status or row.get("status", "recorded")),
                "evidence_ids": refs,
                "citations": " ".join(f"[E:{key}](#evidence-{key})" for key in refs),
                "note": markdown_text(note),
            }
        )

    for finding in data["findings"]:
        if finding["task_id"] not in completed:
            continue
        claim = claims[finding["claim_id"]]
        refs = [e["id"] for e in evidence.values() if e["claim_id"] == claim["id"]]
        supporting = any(
            evidence[e]["stance"] == "supporting"
            and evidence[e]["verification_status"] == "verified"
            for e in refs
        )
        opposing = any(
            evidence[e]["stance"] == "opposing" and evidence[e]["verification_status"] == "verified"
            for e in refs
        )
        fact = (
            claim["kind"] == "direct"
            and claim["status"] == finding["status"] == "supported"
            and supporting
            and not opposing
            and finding["text"] == claim["text"]
        )
        category = (
            "verified_facts"
            if fact
            else "inferences"
            if claim["kind"] == "inference" or claim["status"] == "conditional"
            else "unsupported_claims"
        )
        if category in sections:
            depend("claim", claim)
        entry(
            category,
            "finding",
            finding,
            finding["text"],
            refs,
            note=claim["kind"] + ": " + claim["confidence_rationale"],
            status="source-verified" if fact else claim["status"],
        )
        if opposing:
            entry(
                "contradictions",
                "claim",
                claim,
                claim["text"],
                refs,
                note="Verified opposing evidence is preserved; model agreement does not resolve it",
                status="disputed",
            )
    for section in ("assumptions", "contradictions", "risks", "opportunities"):
        for row in data[section]:
            origin = row.get("provenance", {}).get("task_id")
            if origin and origin not in completed:
                continue
            refs = row.get("details", {}).get("evidence_ids", [])
            entry(
                section,
                section.rstrip("s"),
                row,
                row["text"],
                refs,
                status=(
                    "unverified " + row.get("provenance", {}).get("classification", "assumption")
                )
                if section == "assumptions"
                else row["status"],
            )
    for decision in selected_decisions:
        refs = [
            link["evidence_id"]
            for link in data["decision_evidence"]
            if link["decision_id"] == decision["id"]
        ]
        for link in data["decision_evidence"]:
            if link["decision_id"] == decision["id"] and any(
                key in sections
                for key in ("recommendations", "approved_decisions", "decision_history")
            ):
                depend("decision_evidence", link)
        approvals = [
            review
            for review in data["reviews"]
            if review["status"] in {"approved", "modified"}
            and (review.get("resolution") or {}).get("actor")
            and any(
                change["decision_id"]
                in {decision["id"], decision["details"].get("human_modified_from")}
                for change in review["context"].get("proposed_actions", [])
            )
        ]
        human_approved = decision["status"] == "approved" and bool(approvals)
        section = (
            "approved_decisions"
            if human_approved
            else "decision_history"
            if decision["status"] in {"superseded", "rejected"}
            else "recommendations"
        )
        if section in sections:
            for review in approvals:
                depend("human_review", review)
        note = f"Logical decision {decision['logical_key']}; version {decision['version']}; roadmap: {decision['details'].get('roadmap_diff', '')}"
        if human_approved:
            note += "; human review " + ", ".join(r["id"] for r in approvals)
        elif decision["status"] == "approved":
            note += "; no matching human approval record, not classified as approved human decision"
        entry(
            section,
            "decision",
            decision,
            decision["recommendation"] or decision["text"],
            refs,
            note=note,
            status="human-approved"
            if human_approved
            else "approval-unconfirmed"
            if decision["status"] == "approved"
            else decision["status"],
        )
    question_ids = {task_by_id[t]["question_id"] for t in scope_tasks}
    for row in data["questions"]:
        if row["status"] not in {"addressed", "deferred", "cancelled", "superseded"} and (
            definition.level == "strategic"
            or row["id"] in question_ids
            or row.get("provenance", {}).get("task_id") in scope_tasks
            or bool(set(row.get("provenance", {}).get("task_ids", [])) & scope_tasks)
        ):
            question_projection = {
                key: row[key] for key in ("id", "text", "status", "jurisdiction") if key in row
            }
            entry("open_questions", "question", question_projection, row["text"])
    for task_id in sorted(scope_tasks):
        task = task_by_id[task_id]
        if task["status"] == "completed":
            projection = {
                key: task[key]
                for key in (
                    "id",
                    "text",
                    "status",
                    "completion_criteria",
                    "reason",
                    "objective_id",
                    "decision_id",
                    "parent_id",
                )
            }
            entry(
                "investigation",
                "task",
                projection,
                task["text"],
                note="Completion criteria: " + task["completion_criteria"],
            )
    for row in data["execution_history"]:
        if row["task_id"] in completed:
            projection = {
                key: row[key]
                for key in ("id", "agent", "provider", "model", "status", "retry_count")
            }
            entry(
                "execution",
                "agent_execution",
                projection,
                f"{row['agent']}: {row['provider']}/{row['model']}",
                note=f"Retries: {row['retry_count']}",
            )
    for row in data["usage"]:
        if row["task_id"] in completed:
            entry(
                "execution",
                "usage",
                row,
                f"USD {row['cost']} ({row['cost_kind']}); input tokens {row['input_tokens']}; output tokens {row['output_tokens']}",
                note="Reasoning tokens are included in the output total",
            )
    for row in data["artifacts"]:
        if row.get("task_id") in completed and row["kind"] == "worker_result":
            entry(
                "investigation",
                "artifact",
                row,
                "Original worker output (unverified narrative)",
                note=f"Content hash {row['content_hash']}; stored separately at {row['location']}",
                status="unverified worker report",
            )
    if definition.level == "strategic":
        for row in data["artifacts"]:
            synthesis = row.get("provenance", {}).get("synthesis")
            if synthesis:
                entry(
                    "inferences",
                    "model_synthesis",
                    row,
                    synthesis["summary"],
                    synthesis["evidence_ids"],
                    status="model-assisted strategic inference",
                    note="Generated narrative; never substitutes for original evidence. Blockers: "
                    + "; ".join(synthesis["unresolved_blockers"]),
                )
        for run in data["runs"]:
            if run["status"] in {"completed", "cancelled", "failed"}:
                projection = {key: run[key] for key in ("id", "status", "stop_reason", "wave")}
                projection["completion_assessment"] = run.get("provenance", {}).get(
                    "completion_assessment", {}
                )
                entry(
                    "milestones",
                    "research_run",
                    projection,
                    f"Investigation stopped: {run['stop_reason']} after {run['wave']} wave(s)",
                    note="Completion assessment: "
                    + json.dumps(projection["completion_assessment"]),
                )
        for milestone in data["audit_events"]:
            if milestone["event"] == "research_milestone_recorded":
                entry(
                    "milestones",
                    "milestone",
                    milestone,
                    milestone["details"]["name"],
                    note=milestone["details"]["reason"],
                    status="human-recorded milestone",
                )
    objective_ids = {task_by_id[t].get("objective_id") for t in scope_tasks}
    objective_ids.update(
        oid
        for t in scope_tasks
        for oid in task_by_id[t].get("provenance", {}).get("objective_ids", [])
    )
    for row in data.get("objectives", []):
        if definition.level == "strategic" or row["id"] in objective_ids:
            entry(
                "objective_progress",
                "objective",
                row,
                row["text"],
                note="Acceptance criteria: " + row.get("acceptance_criteria", ""),
            )
    for row in data.get("research_assessments", []):
        if definition.level == "strategic" or row["target_id"] in (scope_tasks | objective_ids):
            refs = sorted(
                {
                    eid
                    for criterion in row["details"].get("criteria", {}).values()
                    for eid in (
                        (criterion.get("proposal") or {}).get("evidence_ids", [])
                        + (criterion.get("proposal") or {}).get("opposing_evidence_ids", [])
                    )
                }
            )
            entry(
                "research_gaps",
                "assessment",
                row,
                row["rationale"],
                refs,
                status=row["state"],
                note=f"{row['target_type']} {row['target_id']}; "
                + json.dumps(row["details"].get("gaps", [])),
            )
    if definition.level == "strategic":
        for row in data.get("investigation_plans", []):
            entry(
                "investigation_strategy",
                "plan",
                row,
                row["payload"]["strategy"],
                note=row["payload"]["rationale"],
            )
    citations = []
    for evidence_id in sorted(referenced):
        item = evidence[evidence_id]
        claim = claims[item["claim_id"]]
        source = sources[item["source_id"]]
        document = source_documents.get(item.get("document_id"))
        original_source = item.get("provenance", {}).get("source_snapshot", {})
        depend("evidence", item)
        depend("claim", claim)
        source_projection = {"id": source["id"], "retrieval_status": source["retrieval_status"]}
        for field, column in (
            ("url", "canonical_url"),
            ("title", "title"),
            ("publisher", "publisher"),
            ("published_at", "published_at"),
            ("jurisdiction", "jurisdiction"),
        ):
            if field not in original_source:
                source_projection[column] = source[column]
        depend("source", source_projection)
        if document:
            depend("source_document", document)
        citations.append(
            {
                "id": evidence_id,
                "claim_id": claim["id"],
                "source_id": source["id"],
                "document_id": item["document_id"],
                "url": original_source.get("url", source["canonical_url"]),
                "publisher": original_source.get("publisher", source["publisher"]),
                "published_at": original_source.get("published_at", source["published_at"]),
                "jurisdiction": original_source.get("jurisdiction", source["jurisdiction"]),
                "title": original_source.get("title", source["title"]),
                "retrieved_at": original_source.get("retrieved_at"),
                "locator": item["locator"],
                "excerpt": item["excerpt"],
                "stance": item["stance"],
                "verification_status": item["verification_status"],
                "retrieval_status": source["retrieval_status"],
                "content_hash": document["content_hash"]
                if document
                else item.get("provenance", {}).get("source_content_hash"),
            }
        )
    context: dict[str, Any] = {
        "project": {key: data["project"][key] for key in ("id", "name", "description")},
        "scope": scope,
        "sections": [
            {
                "name": key,
                "label": LABELS[key],
                "entries": sorted(values, key=lambda item: (item["kind"], item["id"])),
            }
            for key, values in sections.items()
        ],
        "citations": citations,
    }
    return context, dependencies


def render_document(
    context: dict[str, Any], definition: DocumentType, template: str
) -> tuple[str, str]:
    env = template_environment()
    title = env.from_string(definition.title).render(context)
    rendered = env.from_string(template).render({**context, "title": title})
    if len(rendered) > 2_000_000:
        raise ValueError("Rendered document exceeds 2 million characters")
    # This canonical appendix is mandatory even when a custom template omits citations/statuses.
    lines = [rendered, "", "## Evidence and status register (canonical)", ""]
    for section in context["sections"]:
        for item in section["entries"]:
            lines.append(
                f"- `{item['kind']}:{item['id']}` **{section['label']} / {item['status']}**: {item['text']} {item['citations']}"
            )
    for item in context["citations"]:
        url = item["url"].replace("(", "%28").replace(")", "%29")
        lines.extend(
            [
                "",
                f'<a id="evidence-{item["id"]}"></a>',
                f"- **E:{item['id']}** [{markdown_text(item['title']) or 'Source'}]({url})",
                f"  Claim `{item['claim_id']}`; source `{item['source_id']}`; document `{item['document_id']}`; hash `{item['content_hash']}`",
                f"  {markdown_text(item['locator'])}; {item['stance']}; {item['verification_status']}; access: {item['retrieval_status']}",
                f"  Publisher: {markdown_text(item['publisher'])}; publication: {markdown_text(item['published_at'])}; retrieval: {markdown_text(item['retrieved_at'])}; jurisdiction: {markdown_text(item['jurisdiction'])}",
                f"  > {markdown_text(item['excerpt'])}",
            ]
        )
    return title, "\n".join(lines) + "\n"
