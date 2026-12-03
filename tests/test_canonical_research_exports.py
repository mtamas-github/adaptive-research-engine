"""Report selection and publication filtering use only authored local artifacts."""

from __future__ import annotations

import asyncio
import json
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace as N

import pytest

from research_engine.services import research_exports as exports
from research_engine.services.documents import DocumentStore


def export_fixture(monkeypatch, tmp_path):
    project_id, run_id, task_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    run = N(
        id=run_id,
        project_id=project_id,
        provenance={"scope_task_ids": [str(task_id)]},
        settings={"workflow": {"research_only": True}},
        status="review",
        stop_reason="incomplete_coverage",
        active_seconds=25,
        wave=1,
    )

    @asynccontextmanager
    async def transaction():
        async def get(*args):
            return run

        yield N(get=get)

    settings = N(artifact_dir=tmp_path / "artifacts")
    store = DocumentStore(settings.artifact_dir)
    artifacts = []
    for day, report in [
        (1, "# Original historical report\n"),
        (2, "# Latest question answers\n\nUnresolved scope.\n"),
    ]:
        digest, location = store.put(project_id, json.dumps({"report": report}).encode())
        artifacts.append(
            {
                "id": str(uuid.uuid4()),
                "run_id": str(run_id),
                "task_id": str(task_id),
                "kind": "acquisition_outcome",
                "created_at": f"2026-12-0{day}T12:00:00Z",
                "location": location,
                "content_hash": digest,
            }
        )
    data = {
        "execution_history": [],
        "artifacts": artifacts,
        "tasks": [{"id": str(task_id), "status": "blocked", "provenance": {}, "attempt_count": 1}],
        "claims": [
            {
                "id": "claim",
                "task_id": str(task_id),
                "status": "unsupported",
                "text": "Unverified fixture claim",
            }
        ],
        "evidence": [
            {
                "id": "evidence",
                "claim_id": "claim",
                "source_id": "source",
                "verification_status": "unsupported",
                "excerpt": "RESTRICTED ORIGINAL",
                "provenance": {"acquisition_document_id": "document"},
            }
        ],
        "acquisition_documents": [
            {
                "id": "document",
                "source_id": "source",
                "provenance": {"permission": {"quotation": False, "redistribution": False}},
            }
        ],
        "source_passages": [
            {"id": "passage", "acquisition_document_id": "document", "text": "RESTRICTED ORIGINAL"}
        ],
        "sources": [{"id": "source", "document_location": "private-location"}],
        "documents": [],
        "financial_summary": {},
        "usage": [],
        "budgets": [],
    }

    async def snapshot(*args):
        return data

    monkeypatch.setattr(exports, "project_snapshot", snapshot)
    return N(transaction=transaction), settings, run, data


async def test_latest_report_only_and_details_are_separate_without_reclassification(
    monkeypatch, tmp_path
):
    db, settings, run, data = export_fixture(monkeypatch, tmp_path)
    root = await exports.export_research_run(db, settings, run.id)
    from pathlib import Path

    root = Path(root)
    assert (
        root.parent
        == settings.artifact_dir / str(run.project_id) / "runs" / str(run.id) / "exports"
    )
    report = (root / "research/research-report.md").read_text()
    assert report == "# Latest question answers\n\nUnresolved scope.\n"
    assert "Original historical report" not in report
    history = json.loads((root / "research/report-history.json").read_text())
    assert len(history) == 2 and sum(r["latest_for_task"] for r in history) == 1
    assert any(
        "Original historical report" in (root / r["history_file"]).read_text() for r in history
    )
    assert json.loads((root / "research/claims.json").read_text())[0]["status"] == "unsupported"
    assert (
        json.loads((root / "research/evidence.json").read_text())[0]["verification_status"]
        == "unsupported"
    )
    assert json.loads((root / "research/passages.json").read_text())[0]["text"] is None
    assert "RESTRICTED ORIGINAL" not in (root / "research/evidence.json").read_text()
    assert data["source_passages"][0]["text"] == "RESTRICTED ORIGINAL"
    assert (root / "technical/diagnostics.json").is_file() and (
        root / "technical/operation-receipts.json"
    ).is_file()


async def test_missing_latest_does_not_substitute_an_old_successful_report(monkeypatch, tmp_path):
    from pathlib import Path

    db, settings, run, data = export_fixture(monkeypatch, tmp_path)
    await asyncio.to_thread(Path(data["artifacts"][-1]["location"]).unlink)
    root = Path(await exports.export_research_run(db, settings, run.id, tmp_path / "export"))
    assert "No permitted latest narrative" in (root / "research/research-report.md").read_text()
    assert "Original historical report" not in (root / "research/research-report.md").read_text()
    history = json.loads((root / "research/report-history.json").read_text())
    assert history[-1]["latest_for_task"] and "missing" in history[-1]["unavailable"]


async def test_redistribution_never_opens_raw_report_artifacts(monkeypatch, tmp_path):
    from pathlib import Path

    db, settings, run, _ = export_fixture(monkeypatch, tmp_path)

    def blocked(*args):
        raise AssertionError("Raw private report must not be opened")

    monkeypatch.setattr(DocumentStore, "read", blocked)
    root = Path(
        await exports.export_research_run(
            db, settings, run.id, tmp_path / "export", redistribution=True
        )
    )
    assert "Research report unavailable" in (root / "research/research-report.md").read_text()
    assert not list((root / "research/history").glob("*.md"))
    inventory = (root / "research/report-history.json").read_text()
    assert "requires content review" in inventory and str(settings.artifact_dir) not in inventory


async def test_historical_worker_report_remains_exportable_without_legacy_runtime(
    monkeypatch, tmp_path
):
    from pathlib import Path

    db, settings, run, data = export_fixture(monkeypatch, tmp_path)
    run.settings = {"workflow": {"research_only": False}}
    data["artifacts"] = []
    digest, location = DocumentStore(settings.artifact_dir).put(
        run.project_id, json.dumps({"report": "# Saved historical worker report\n"}).encode()
    )
    data["execution_history"] = [
        {
            "id": str(uuid.uuid4()),
            "run_id": str(run.id),
            "task_id": run.provenance["scope_task_ids"][0],
            "agent": "researcher",
            "created_at": "2026-12-01T12:00:00Z",
            "status": "completed",
            "provenance": {},
            "output": {"artifact_location": location, "content_hash": digest},
        }
    ]
    root = Path(await exports.export_research_run(db, settings, run.id, tmp_path / "export"))
    assert (
        root / "research/research-report.md"
    ).read_text() == "# Saved historical worker report\n"
    assert json.loads((root / "manifest.json").read_text())["research_only"] is False


async def test_report_hash_mismatch_remains_a_provenance_failure(monkeypatch, tmp_path):
    from pathlib import Path

    db, settings, run, data = export_fixture(monkeypatch, tmp_path)
    await asyncio.to_thread(Path(data["artifacts"][-1]["location"]).write_text, "tampered")
    with pytest.raises(ValueError, match="hash mismatch"):
        await exports.export_research_run(db, settings, run.id, tmp_path / "export")


def canonical_fixture(monkeypatch, tmp_path):
    """Saved inputs/report, with a spy on the existing canonical renderer only."""

    from research_engine.agents.acquisition import InvestigationInput
    from research_engine.config import Configuration
    from research_engine.services import acquisition, answers
    from research_engine.workflow import engine as workflow

    db, settings, run, data = export_fixture(monkeypatch, tmp_path)
    config = Configuration()
    run.settings = config.model_dump(mode="json")
    run.provenance["execution_protocol"] = "canonical-v1"
    settings.storage_dir, settings.prompt_dir = tmp_path / "originals", None
    task_id = run.provenance["scope_task_ids"][0]
    frozen = InvestigationInput(
        payload={
            "controller_protocol": "canonical-v1",
            "config_hash": config.fingerprint(),
            "brief": {
                "question": "Fictional question",
                "completion_criteria": "Fictional coverage",
            },
            "project_config": {},
            "scope": {},
        }
    )
    data["execution_history"] = [
        {
            "id": str(uuid.uuid4()),
            "run_id": str(run.id),
            "task_id": task_id,
            "agent": "acquisition_snapshot",
            "operation_key": f"{task_id}:acquisition:inputs",
            "status": "completed",
            "output": frozen.model_dump(mode="json"),
            "created_at": "2026-12-01T12:00:00Z",
            "provenance": {},
        }
    ]
    coverage = {
        "complete": False,
        "stop_reason": "coverage_stage_budget_exhausted",
        "requirements": [],
    }
    digest, location = DocumentStore(settings.artifact_dir).put(
        run.project_id,
        json.dumps({"report": "# Saved pre-evidence answer\n", "coverage": coverage}).encode(),
    )
    data["artifacts"][-1].update(content_hash=digest, location=location)
    calls = []

    class ExistingEngine:
        def __init__(self, *args):
            calls.append("construct-existing-engine")

    class ExistingController:
        def __init__(self, engine, project_id, run_id, task_id):
            assert project_id == run.project_id and run_id == run.id
            self.task_id = task_id

        def apply_inputs(self, value):
            assert value == frozen
            calls.append("frozen-inputs")

        async def restore(self):
            calls.append("read-receipts")

        async def run(self, *args):
            raise AssertionError("Export must never execute the controller")

    async def same_reporter(controller, passed):
        assert passed == coverage
        calls.append("canonical-reporter")
        return "# Partial research findings\n\nPersisted fictional verified finding [E:existing].\n\nReassessment remains pending.\n"

    monkeypatch.setattr(workflow, "Engine", ExistingEngine)
    monkeypatch.setattr(acquisition, "EvidenceAcquisition", ExistingController)
    monkeypatch.setattr(answers, "render_answer_report", same_reporter)
    return db, settings, run, data, calls


async def test_canonical_export_renders_existing_evidence_without_executing_workflow(
    monkeypatch, tmp_path
):
    import copy
    from pathlib import Path

    db, settings, run, data, calls = canonical_fixture(monkeypatch, tmp_path)
    before = copy.deepcopy(data)
    root = Path(await exports.export_research_run(db, settings, run.id, tmp_path / "export"))
    assert calls == [
        "construct-existing-engine",
        "frozen-inputs",
        "read-receipts",
        "canonical-reporter",
    ]
    current = (root / "research/research-report.md").read_text()
    assert (
        "Persisted fictional verified finding" in current
        and "Reassessment remains pending" in current
    )
    assert "Saved pre-evidence answer" not in current
    history = json.loads((root / "research/report-history.json").read_text())
    assert any(
        "Saved pre-evidence answer" in (root / entry["history_file"]).read_text()
        for entry in history
    )
    generation = json.loads((root / "technical/report-generation.json").read_text())
    assert generation[0]["coverage_reassessed"] is False and generation[0]["provider_calls"] == 0
    manifest = json.loads((root / "manifest.json").read_text())
    assert manifest["reports_refreshed_from_persisted_evidence"] is True
    assert manifest["question_coverage_reassessed_by_export"] is False
    assert data == before


async def test_canonical_export_without_frozen_inputs_keeps_saved_report(monkeypatch, tmp_path):
    from pathlib import Path

    db, settings, run, data, calls = canonical_fixture(monkeypatch, tmp_path)
    data["execution_history"] = []
    root = Path(await exports.export_research_run(db, settings, run.id, tmp_path / "export"))
    assert "# Saved pre-evidence answer" in (root / "research/research-report.md").read_text()
    assert "canonical-reporter" not in calls
    generation = json.loads((root / "technical/report-generation.json").read_text())
    assert "Frozen canonical inputs unavailable" in generation[0]["unavailable"]


async def test_canonical_redistribution_does_not_construct_or_open_private_reporter(
    monkeypatch, tmp_path
):
    from pathlib import Path

    db, settings, run, _, calls = canonical_fixture(monkeypatch, tmp_path)

    def blocked(*args):
        raise AssertionError("Redistribution must not open raw artifacts")

    monkeypatch.setattr(DocumentStore, "read", blocked)
    root = Path(
        await exports.export_research_run(
            db, settings, run.id, tmp_path / "export", redistribution=True
        )
    )
    assert calls == []
    assert "Research report unavailable" in (root / "research/research-report.md").read_text()
    assert json.loads((root / "technical/report-generation.json").read_text()) == []
    assert (
        json.loads((root / "manifest.json").read_text())[
            "reports_refreshed_from_persisted_evidence"
        ]
        is False
    )
