"""Separate factual research exports from metadata-only technical diagnostics."""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from research_engine.config import Settings
from research_engine.db.models import ResearchRun
from research_engine.db.session import Database
from research_engine.services.documents import DocumentStore
from research_engine.services.reporting import json_value, project_snapshot, publication_snapshot


async def export_research_run(
    db: Database,
    settings: Settings,
    run_id: uuid.UUID,
    output: Path | None = None,
    *,
    redistribution: bool = False,
) -> str:
    async with db.transaction() as session:
        run = await session.get(ResearchRun, run_id)
        if not run or not run.settings.get("workflow", {}).get("research_only"):
            raise ValueError("Select a research-only run")
        project_id = run.project_id
        scope = run.provenance.get("scope_task_ids", [])
    data = publication_snapshot(
        await project_snapshot(db, project_id), redistribution=redistribution
    )
    operations = [e for e in data["execution_history"] if e["run_id"] == str(run_id)]
    task_ids = set(scope) | {e["task_id"] for e in operations if e.get("task_id")}
    tasks = [t for t in data["tasks"] if t["id"] in task_ids]
    claims = [c for c in data["claims"] if c["task_id"] in task_ids]
    claim_ids = {c["id"] for c in claims}
    evidence = [e for e in data["evidence"] if e["claim_id"] in claim_ids]
    docs = {e["provenance"].get("acquisition_document_id") for e in evidence}
    docs |= {
        e["output"].get("document_id")
        for e in operations
        if e["agent"] == "acquisition_fetch" and isinstance(e.get("output"), dict)
    }
    versions = [d for d in data["acquisition_documents"] if d["id"] in docs]
    source_ids = {d["source_id"] for d in versions}
    artifacts = [
        a
        for a in data["artifacts"]
        if a["run_id"] == str(run_id) and a["kind"] == "acquisition_outcome"
    ]
    # Internal content-addressed artifacts are read only for internal exports;
    # external publication is a reviewed, redacted data export, never a raw dump.
    reports = []
    if not redistribution:
        store = DocumentStore(settings.artifact_dir)
        for artifact in artifacts:
            payload = json.loads(
                store.read(project_id, artifact["location"], artifact["content_hash"])
            )
            if payload.get("report"):
                reports.append(payload["report"])
    root = output or settings.artifact_dir / str(run_id) / "research-only"
    root = root / datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    await asyncio.to_thread((root / "research").mkdir, parents=True, exist_ok=True)
    await asyncio.to_thread((root / "technical").mkdir, parents=True, exist_ok=True)

    async def save(relative: str, value: Any) -> None:
        await asyncio.to_thread(
            (root / relative).write_text,
            json.dumps(value, indent=2, ensure_ascii=False, default=json_value) + "\n",
        )

    await asyncio.to_thread(
        (root / "research/research-report.md").write_text,
        "\n\n---\n\n".join(reports)
        if reports
        else "# Research report unavailable\n\nNo completed narrative is available for this export scope. No report was reconstructed.\n",
    )
    await save(
        "research/coverage.json",
        [
            {
                "task_id": t["id"],
                "status": t["status"],
                "coverage": t["provenance"].get("acquisition_coverage"),
                "factual_critique": t["provenance"].get("factual_critique"),
            }
            for t in tasks
        ],
    )
    await save(
        "research/claims-and-evidence.json",
        {
            "claims": claims,
            "evidence": evidence,
            "passages": [
                p for p in data["source_passages"] if p["acquisition_document_id"] in docs
            ],
        },
    )
    await save(
        "research/source-register.json",
        {"sources": [s for s in data["sources"] if s["id"] in source_ids], "versions": versions},
    )
    await save("technical/resolved-configuration.json", run.settings)
    await save(
        "technical/operation-receipts.json",
        [
            {
                k: e[k]
                for k in [
                    "id",
                    "agent",
                    "status",
                    "provider",
                    "model",
                    "duration_seconds",
                    "retry_count",
                    "error",
                ]
            }
            | {
                "usage_receipts": e["provenance"].get("usage_receipts", []),
                "failure": e["provenance"].get("failure"),
                "effective_settings": e["provenance"].get("effective_settings"),
            }
            for e in operations
        ],
    )
    await save(
        "technical/retrieval-diagnostics.json",
        [
            {
                "id": e["id"],
                "kind": e["agent"],
                "result": (
                    {
                        "request_id": e["output"].get("request_id"),
                        "results": [
                            {"url": r["url"], "title": r["title"]}
                            for r in e["output"].get("results", [])
                        ],
                    }
                    if e["agent"] == "acquisition_search"
                    else e.get("output")
                ),
                "request_artifact": e["provenance"].get("request_artifact"),
            }
            for e in operations
            if e["agent"] in {"acquisition_search", "acquisition_fetch"}
            and isinstance(e.get("output"), dict)
        ],
    )
    await save(
        "technical/expenditure-and-budget.json",
        {
            "project_financial_summary": data["financial_summary"],
            "run_usage": [u for u in data["usage"] if u["run_id"] == str(run_id)],
            "budgets": [
                b
                for b in data["budgets"]
                if b["scope"] == "project" or b["scope_id"] in {str(run_id), *task_ids}
            ],
        },
    )
    await save(
        "manifest.json",
        {
            "run_id": str(run_id),
            "project_id": str(project_id),
            "research_only": True,
            "commercial_analysis": False,
            "redistribution": redistribution,
            "private_research_export": not redistribution,
            "reports_reconstructed": False,
            "export_provider_calls_executed": False,
        },
    )
    return str(root)
