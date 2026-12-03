"""Lexical relevance over project-scoped records, with explicit bounded projections.

Original rows and evidence remain authoritative. Compressed text is navigation context only.
No embedding calls are needed for the current structured store.
"""

from __future__ import annotations

import json
import re
from typing import Any

from research_engine.services.reporting import json_value


def terms(value: Any) -> set[str]:
    return set(re.findall(r"\w{3,}", json.dumps(value, default=json_value).casefold()))


def relevance(row: dict[str, Any], query: set[str]) -> int:
    return len(terms(row) & query)


def compressed(value: Any, chars: int = 1200) -> Any:
    if isinstance(value, str):
        return (
            value if len(value) <= chars else value[:chars] + " [abridged; consult original record]"
        )
    if isinstance(value, dict):
        return {
            k: v if k in {"task_action_registry", "decision_registry"} else compressed(v, chars)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [compressed(v, chars) for v in value]
    return value


def bounded_context(value: dict[str, Any], max_chars: int) -> dict[str, Any]:
    """Progressively compress projections, preserving IDs and signalling omissions."""
    result = value
    for size in (2000, 1000, 500, 200, 80):
        if len(json.dumps(result, default=json_value)) <= max_chars:
            return result
        result = compressed(result, size)

    # Keep ranked prefixes rather than raising on a long investigation. Full inputs
    # are persisted as plan context artifacts before this final packing stage.
    def trim(item: Any, count: int) -> Any:
        if isinstance(item, dict):
            return {
                k: v
                if k in {"mandatory_records", "task_action_registry", "decision_registry"}
                else trim(v, count)
                for k, v in item.items()
            }
        if isinstance(item, list):
            return [trim(v, count) for v in item[:count]]
        return item

    for count in (30, 15, 8, 3, 1):
        candidate = trim(result, count)
        candidate["compression"] = {
            "omitted_records": True,
            "instruction": "Request original records before asserting evidence coverage; see full_context_artifact. Mandatory overflow is recorded in the manifest.",
        }
        if len(json.dumps(candidate, default=json_value)) <= max_chars:
            return dict(candidate)
    return {
        "compression": {
            "context_overflow": True,
            "instruction": "Evidence insufficient: consult full_context_artifact before conclusions",
        },
        "full_context_artifact": value.get("full_context_artifact"),
    }


def knowledge_context(data: dict[str, Any], query: str) -> dict[str, Any]:
    tokens = terms(query)
    project = data["project"]
    context: dict[str, Any] = {
        "project": {
            "id": project["id"],
            "description": project["description"],
            "name": project["name"],
        },
        "trusted_project_configuration": project["settings"].get("research_config", {}),
        "knowledge": {},
        "mandatory_records": [],
        "evidence_notice": "Backgrounds and generated summaries are provisional navigation data; only original independently verified evidence supports factual conclusions.",
    }
    tables = (
        "objectives",
        "domains",
        "tasks",
        "task_dependencies",
        "task_domains",
        "findings",
        "claims",
        "evidence",
        "assumptions",
        "contradictions",
        "risks",
        "opportunities",
        "decisions",
        "decision_evidence",
        "questions",
        "investigation_plans",
        "research_assessments",
        "reviews",
    )
    for table in tables:
        rows = data.get(table, [])
        mandatory = [
            r
            for r in rows
            if (table == "decisions" and r["status"] == "approved")
            or (
                table in {"contradictions", "risks"}
                and r["status"] not in {"resolved", "dismissed"}
            )
            or r.get("details", {}).get("severity") == "critical"
            or r.get("provenance", {}).get("material_blocker")
            or r.get("context", {}).get("critical_blocker")
        ]
        mandatory_ids = {r["id"] for r in mandatory}
        ranked = sorted(
            rows, key=lambda r: (-int(r["id"] in mandatory_ids), -relevance(r, tokens), r["id"])
        )
        # Never cap history by recency; an old matching finding outranks 50 newer unrelated ones.
        context["knowledge"][table] = [
            compressed(
                {
                    k: v
                    for k, v in row.items()
                    if k
                    not in (
                        {"context", "created_at", "updated_at"}
                        if table == "investigation_plans"
                        else {"created_at", "updated_at"}
                    )
                },
                1600,
            )
            for row in ranked[: max(30, len(mandatory))]
        ]
        context["mandatory_records"].extend(
            {
                "table": table,
                "id": r["id"],
                "status": r.get("status"),
                "text": r.get("text", "")[:500],
            }
            for r in mandatory
        )
    return context
