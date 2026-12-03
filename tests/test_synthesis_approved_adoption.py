"""Approved reference repair creates a version; export and financial history stay read-only."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from sqlalchemy import select
from test_acquisition_controller import controller as controller
from test_continuation_report_scope import report_continuation as report_continuation
from test_retained_continuation_processing import continuation as continuation

from research_engine.agents.answers import FactualSynthesisBatch
from research_engine.db.models import AgentExecution, Artifact, AuditEvent
from research_engine.services import answers
from research_engine.services.acquisition_store import digest
from research_engine.services.reporting import project_snapshot
from research_engine.services.research_exports import export_research_run
from research_engine.services.tasks import TaskRepository


async def test_approved_unpaid_version_preserves_rejection_receipt_fallback_and_export_history(
    report_continuation, tmp_path
):
    c, settings, _, _, coverage = report_continuation
    fallback = await answers.synthesize_research(c, coverage, allow_model=False)
    candidate = FactualSynthesisBatch.model_validate(
        {
            "sections": fallback["sections"],
            "dispositions": [
                {**d, "status": "included"}
                for d in fallback["dispositions"]
                if d["status"] != "excluded"
            ],
            "gap_reconciliations": fallback["gap_reconciliations"],
        }
    )
    candidate.sections[0].title = "SIMULATED reviewed consolidated result"
    original = candidate.model_copy(deep=True)
    missing = original.sections[0].statements[0].evidence_ids.pop()
    prepared = await answers.prepare_synthesis(c, coverage)
    with pytest.raises(ValueError, match="Every synthesis premise needs its own source reference"):
        answers.validate_synthesis_batch(original, prepared["contexts"][0])
    answers.validate_synthesis_batch(candidate, prepared["contexts"][0])

    original_raw = original.model_dump_json().encode()
    original_hash, original_location = c.engine.artifacts.put(c.project_id, original_raw)
    approval = {
        "actor": "human",
        "authorization": "OFFLINE FIXTURE: approve unpaid adoption of this reviewed reference repair",
        "original_response_hash": original_hash,
        "candidate_hash": digest(candidate.model_dump_json()),
        "reference_diff": [{"field": "sections[0].statements[0].evidence_ids", "added": missing}],
        "evidence_status_changes": False,
        "paid_calls": 0,
    }
    async with c.engine.db.transaction() as session:
        rejected = Artifact(
            project_id=c.project_id,
            run_id=c.run_id,
            task_id=c.task_id,
            kind="acquisition_rejected_output",
            content_hash=original_hash,
            location=original_location,
            provenance={"authoritative_evidence": False},
        )
        session.add(rejected)
        failed = AgentExecution(
            project_id=c.project_id,
            run_id=c.run_id,
            task_id=c.task_id,
            agent="acquisition_writer",
            operation_key=f"{c.task_id}:fixture-rejected-report",
            status="failed",
            provider="offline-fixture",
            error="BudgetExhausted",
            provenance={
                "failure": {"message": "Original fixture reference validation failed"},
                "response_artifact": {"content_hash": original_hash, "location": original_location},
            },
        )
        session.add(failed)
        await session.flush()
        approval["failed_execution_id"] = str(failed.id)

    before = await project_snapshot(c.engine.db, c.project_id)
    adopted = copy.deepcopy(fallback)
    adopted.update(
        sections=[section.model_dump(mode="json") for section in candidate.sections],
        dispositions=[d for d in fallback["dispositions"] if d["status"] == "excluded"]
        + [d.model_dump(mode="json") for d in candidate.dispositions],
        gap_reconciliations=[
            note.model_dump(mode="json") for note in candidate.gap_reconciliations
        ],
        synthesis_status="consolidated",
        deferred_batches=[],
        adoption=approval,
    )
    rows, _ = await answers._records(c)
    adopted["report"] = answers.render_factual_synthesis(c, coverage, adopted, rows)
    raw = json.dumps(adopted, sort_keys=True, ensure_ascii=False).encode()
    hash_, location = c.engine.artifacts.put(c.project_id, raw)

    async def persist_approved_version():
        async with c.engine.db.transaction() as session:
            await TaskRepository(session, c.project_id).project_lock()
            existing = await session.scalar(
                select(Artifact).where(
                    Artifact.project_id == c.project_id,
                    Artifact.kind == "factual_research_synthesis",
                    Artifact.content_hash == hash_,
                )
            )
            if existing:
                return existing.id
            version = Artifact(
                project_id=c.project_id,
                run_id=c.run_id,
                task_id=c.task_id,
                kind="factual_research_synthesis",
                content_hash=hash_,
                location=location,
                provenance={"authoritative_evidence": False, "adoption": approval},
            )
            session.add(version)
            await session.flush()
            session.add(
                AuditEvent(
                    project_id=c.project_id,
                    run_id=c.run_id,
                    task_id=c.task_id,
                    actor="human",
                    event="factual_synthesis_adopted",
                    details={**approval, "adopted_artifact_id": str(version.id)},
                )
            )
            return version.id

    adopted_id = await persist_approved_version()
    assert await persist_approved_version() == adopted_id
    after = await project_snapshot(c.engine.db, c.project_id)
    for key in before:
        if key not in {"artifacts", "audit_events"}:
            assert after[key] == before[key], key
    assert len(after["artifacts"]) == len(before["artifacts"]) + 1
    assert len(after["audit_events"]) == len(before["audit_events"]) + 1
    assert c.engine.artifacts.read(c.project_id, original_location, original_hash) == original_raw
    root = Path(await export_research_run(c.engine.db, settings, c.run_id, tmp_path / "export"))
    report = (root / "research/research-report.md").read_text()
    assert "SIMULATED reviewed consolidated result" in report
    assert "Retained findings pending narrative consolidation" not in report
    assert "partial; unresolved criteria remain" in report
    history = json.loads((root / "research/report-history.json").read_text())
    assert any(
        "Retained findings pending narrative consolidation"
        in (root / entry["history_file"]).read_text()
        for entry in history
        if entry.get("history_file")
    )
    assert any(entry["id"] == str(adopted_id) and entry["latest_for_task"] for entry in history)
    exported = json.loads((root / "technical/factual-synthesis.json").read_text())
    assert exported[str(c.task_id)]["adoption"] == approval
    assert await project_snapshot(c.engine.db, c.project_id) == after
