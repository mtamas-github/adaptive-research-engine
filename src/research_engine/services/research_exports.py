"""Latest task reports with separate evidence detail, history and diagnostics."""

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


def _report_candidates(
    artifacts: list[dict[str, Any]], operations: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Read historical result formats without retaining their execution paths."""
    result = [
        {
            "id": a["id"],
            "task_id": a.get("task_id"),
            "created_at": a["created_at"],
            "kind": a["kind"],
            "location": a["location"],
            "content_hash": a["content_hash"],
        }
        for a in artifacts
        if a["kind"] in {"acquisition_outcome", "factual_research_synthesis"}
    ]
    for operation in operations:
        output = operation.get("output") or {}
        if (
            operation["agent"] == "researcher"
            and output.get("artifact_location")
            and output.get("content_hash")
        ):
            result.append(
                {
                    "id": operation["id"],
                    "task_id": operation.get("task_id"),
                    "created_at": operation["created_at"],
                    "kind": "historical_worker_report",
                    "location": output["artifact_location"],
                    "content_hash": output["content_hash"],
                }
            )
    return sorted(result, key=lambda r: (r["created_at"], r["id"]))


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
        if not run:
            raise ValueError("Unknown research run")
        project_id = run.project_id
        scope = run.provenance.get("scope_task_ids", [])
    data = publication_snapshot(
        await project_snapshot(db, project_id), redistribution=redistribution
    )
    operations = [e for e in data["execution_history"] if e["run_id"] == str(run_id)]
    artifacts = [a for a in data["artifacts"] if a["run_id"] == str(run_id)]
    task_ids = (
        set(scope)
        | {e["task_id"] for e in operations if e.get("task_id")}
        | {a["task_id"] for a in artifacts if a.get("task_id")}
    )
    tasks = [t for t in data["tasks"] if t["id"] in task_ids]
    claims = [c for c in data["claims"] if c["task_id"] in task_ids]
    claim_ids = {c["id"] for c in claims}
    evidence = [e for e in data["evidence"] if e["claim_id"] in claim_ids]
    docs = {e["provenance"].get("acquisition_document_id") for e in evidence} | {
        e["output"].get("document_id")
        for e in operations
        if e["agent"] == "acquisition_fetch" and isinstance(e.get("output"), dict)
    }
    versions = [d for d in data["acquisition_documents"] if d["id"] in docs]
    source_ids = {d["source_id"] for d in versions} | {e["source_id"] for e in evidence}
    root = (
        output or settings.artifact_dir / str(project_id) / "runs" / str(run_id) / "exports"
    ) / datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    for relative in ("research", "technical", "research/history", "research/tasks"):
        await asyncio.to_thread((root / relative).mkdir, parents=True, exist_ok=True)

    async def save(relative: str, value: Any) -> None:
        await asyncio.to_thread(
            (root / relative).write_text,
            json.dumps(value, indent=2, ensure_ascii=False, default=json_value) + "\n",
            encoding="utf-8",
        )

    candidates = _report_candidates(artifacts, operations)
    latest: dict[str, str] = {}
    for kind in (
        "historical_worker_report",
        "acquisition_outcome",
        "factual_research_synthesis",
    ):
        latest.update(
            {str(r.get("task_id") or "unscoped"): r["id"] for r in candidates if r["kind"] == kind}
        )
    reports: dict[str, str] = {}
    latest_payloads: dict[str, dict[str, Any]] = {}
    latest_kinds: dict[str, str] = {}
    consolidated: dict[str, list[str]] = {}
    inventory = []
    if not redistribution:
        store = DocumentStore(settings.artifact_dir)
        for candidate in candidates:
            task_id = str(candidate.get("task_id") or "unscoped")
            entry = {**candidate, "latest_for_task": latest[task_id] == candidate["id"]}
            try:
                payload = json.loads(
                    store.read(project_id, candidate["location"], candidate["content_hash"])
                )
            except FileNotFoundError:
                entry["unavailable"] = (
                    "Persisted report artifact is missing; no report reconstructed"
                )
                inventory.append(entry)
                continue
            report = payload.get("report")
            if not isinstance(report, str) or not report:
                if entry["latest_for_task"] and candidate["kind"] == "acquisition_outcome":
                    latest_payloads[task_id] = payload
                entry["unavailable"] = (
                    "Persisted result contains no narrative; no older report substituted"
                )
                inventory.append(entry)
                continue
            history = f"research/history/{candidate['id']}.md"
            await asyncio.to_thread((root / history).write_text, report, encoding="utf-8")
            entry["history_file"] = history
            if entry["latest_for_task"]:
                reports[task_id] = report
                latest_kinds[task_id] = candidate["kind"]
                if candidate["kind"] in {"acquisition_outcome", "factual_research_synthesis"}:
                    latest_payloads[task_id] = payload
                task_file = f"research/tasks/{task_id}.md"
                await asyncio.to_thread((root / task_file).write_text, report, encoding="utf-8")
                entry["latest_file"] = task_file
            inventory.append(entry)
    else:
        inventory = [
            {
                **r,
                "latest_for_task": latest[str(r.get("task_id") or "unscoped")] == r["id"],
                "unavailable": "Raw reports require source-specific publication review; no raw artifact read",
            }
            for r in candidates
        ]
    generation = []
    if not redistribution and run.provenance.get("execution_protocol") == "canonical-v1":
        # Render current persisted evidence with the same question reporter. This
        # is not workflow execution: no provider, acquisition, repair, review,
        # settlement or checkpoint is invoked and raw reports remain in history.
        from research_engine.agents.acquisition import InvestigationInput
        from research_engine.config import Configuration
        from research_engine.providers.openai import StructuredProvider
        from research_engine.services.acquisition import EvidenceAcquisition
        from research_engine.services.answers import render_answer_report
        from research_engine.workflow.engine import Engine

        config = Configuration.model_validate(run.settings)
        engine = Engine(db, settings, config, StructuredProvider(config, settings.prompt_dir))
        for task in tasks:
            task_id = task["id"]
            payload = latest_payloads.get(task_id, {})
            coverage = payload.get("coverage")
            if not isinstance(coverage, dict) or task_id not in reports:
                continue
            epoch = task["provenance"].get("investigation_epoch")
            key = f"{task_id}:acquisition:inputs"
            if epoch:
                key = f"epoch:{epoch}:" + key
            snapshots = [
                e
                for e in operations
                if e.get("task_id") == task_id
                and e.get("operation_key") == key
                and e["agent"] == "acquisition_snapshot"
                and e["status"] == "completed"
            ]
            if not snapshots:
                generation.append(
                    {
                        "task_id": task_id,
                        "unavailable": "Frozen canonical inputs unavailable; saved report retained",
                    }
                )
                continue
            frozen = InvestigationInput.model_validate(snapshots[-1]["output"])
            if (
                frozen.payload.get("controller_protocol") != "canonical-v1"
                or frozen.payload.get("config_hash") != config.fingerprint()
            ):
                generation.append(
                    {
                        "task_id": task_id,
                        "unavailable": "Frozen canonical inputs incompatible; saved report retained",
                    }
                )
                continue
            controller = EvidenceAcquisition(engine, project_id, run_id, uuid.UUID(task_id))
            controller.epoch = epoch
            controller.apply_inputs(frozen)
            await controller.restore()  # Verified receipts only; never performs retrieval.
            is_synthesis = latest_kinds.get(task_id) == "factual_research_synthesis"
            if is_synthesis:
                controller.factual_synthesis = payload
            reports[task_id] = await render_answer_report(controller, coverage)
            if is_synthesis:
                declared = set(payload.get("source_task_ids", []))
                validated = {str(identifier) for identifier in controller.knowledge_task_ids}
                if declared != validated:
                    raise ValueError(
                        "Consolidated report scope differs from validated task lineage"
                    )
                consolidated[task_id] = sorted(declared)
            await asyncio.to_thread(
                (root / f"research/tasks/{task_id}.md").write_text,
                reports[task_id],
                encoding="utf-8",
            )
            generation.append(
                {
                    "task_id": task_id,
                    "method": "persisted_factual_synthesis"
                    if is_synthesis
                    else "canonical_reporter_from_persisted_coverage_and_evidence",
                    "coverage_reassessed": False,
                    "provider_calls": 0,
                    "original_report_artifact_id": latest[task_id],
                }
            )
    historical_tasks = {
        source
        for task_id, sources in consolidated.items()
        for source in sources
        if source != task_id
    }
    current_reports = {key: value for key, value in reports.items() if key not in historical_tasks}
    for entry in inventory:
        if entry.get("task_id") in historical_tasks:
            entry["consolidated_into"] = [
                key for key, sources in consolidated.items() if entry["task_id"] in sources
            ]
    if len(current_reports) == 1:
        report = next(iter(current_reports.values()))
    elif current_reports:
        report = "\n\n---\n\n".join(
            f"# Investigation {task_id}\n\n{value}"
            for task_id, value in sorted(current_reports.items())
        )
    else:
        report = "# Research report unavailable\n\nNo permitted latest narrative is available for this export scope. No report was reconstructed and no historical narrative was substituted.\n"
    await asyncio.to_thread(
        (root / "research/research-report.md").write_text, report, encoding="utf-8"
    )
    await save("research/report-history.json", inventory)
    await save("technical/report-generation.json", generation)
    await save(
        "technical/factual-synthesis.json",
        {
            key: value
            for key, value in latest_payloads.items()
            if latest_kinds.get(key) == "factual_research_synthesis"
        },
    )
    await save(
        "research/coverage.json",
        [
            {
                "task_id": t["id"],
                "status": t["status"],
                "coverage": t["provenance"].get("acquisition_coverage")
                or latest_payloads.get(t["id"], {}).get("coverage"),
                "factual_critique": t["provenance"].get("factual_critique"),
            }
            for t in tasks
        ],
    )
    await save("research/claims.json", claims)
    await save("research/evidence.json", evidence)
    await save(
        "research/passages.json",
        [p for p in data["source_passages"] if p["acquisition_document_id"] in docs],
    )
    await save(
        "research/source-register.json",
        {"sources": [s for s in data["sources"] if s["id"] in source_ids], "versions": versions},
    )
    await save("technical/resolved-configuration.json", run.settings)
    dispatch_usage: dict[str, dict[str, Any]] = {}
    for event in data.get("audit_events", []):
        if event["run_id"] != str(run_id):
            continue
        detail = event["details"]
        if event["event"] == "provider_dispatch_started":
            dispatch_usage.setdefault(detail["execution_id"], {}).setdefault(
                detail["dispatch_id"], None
            )
        elif event["event"] == "provider_usage_received":
            dispatch_usage.setdefault(detail["execution_id"], {})[detail["dispatch_id"]] = detail[
                "receipt"
            ]
    await save(
        "technical/operation-receipts.json",
        [
            {
                k: e.get(k)
                for k in (
                    "id",
                    "operation_key",
                    "task_id",
                    "agent",
                    "status",
                    "provider",
                    "model",
                    "created_at",
                    "duration_seconds",
                    "retry_count",
                    "error",
                )
            }
            | {
                "dispatch_ids": list(dispatch_usage.get(e["id"], {})),
                "missing_receipt_dispatch_ids": [
                    i for i, r in dispatch_usage.get(e["id"], {}).items() if r is None
                ],
                "usage_receipts": [r for r in dispatch_usage[e["id"]].values() if r is not None]
                if e["id"] in dispatch_usage
                else e["provenance"].get("usage_receipts", []),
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
        "technical/diagnostics.json",
        {
            "run_id": str(run_id),
            "status": run.status,
            "stop_reason": run.stop_reason,
            "active_seconds": run.active_seconds,
            "wave": run.wave,
            "tasks": [
                {
                    "task_id": t["id"],
                    "status": t["status"],
                    "error": t.get("error"),
                    "failure": t["provenance"].get("failure"),
                    "attempt_count": t.get("attempt_count"),
                }
                for t in tasks
            ],
        },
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
            "research_only": bool(run.settings.get("workflow", {}).get("research_only")),
            "commercial_analysis_executed_by_export": False,
            "redistribution": redistribution,
            "private_research_export": not redistribution,
            "reports_reconstructed": False,
            "reports_refreshed_from_persisted_evidence": any(g.get("method") for g in generation),
            "question_coverage_reassessed_by_export": False,
            "latest_report_per_task": True,
            "report_history_preserved": True,
            "export_provider_calls_executed": False,
        },
    )
    return str(root)
