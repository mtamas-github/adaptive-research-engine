from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
from test_acquisition import seed_native

from research_engine.acquisition_config import AcquisitionScope
from research_engine.agents.acquisition import SearchPlan
from research_engine.config import Configuration
from research_engine.db.models import AgentExecution, ResearchRun, ResearchTask
from research_engine.providers.diagnostics import SemanticValidationError
from research_engine.services.acquisition import EvidenceAcquisition
from research_engine.services.acquisition_recovery import recover_acquisition
from research_engine.services.documents import DocumentStore
from research_engine.services.reporting import project_snapshot
from research_engine.services.run_diagnostics import execution_failure, run_diagnostics
from research_engine.services.search_plan import search_contract, validate_search_plan

FIXTURE = Path(__file__).parent / "fixtures/acquisition-planner-rejection"
RESPONSE_HASH = "adb9f4a0d40ddf92dcf31fd1ed000cb26f1e4674916dec52f1b90cb7f0c4bdd5"
REQUEST_HASH = "6f035c9fc9af3b3940ba892c8a15dd244c7fd81978e1db1597022c46b7e9cebf"


def preserved():
    request = json.loads((FIXTURE / "request.json").read_text())
    return request, SearchPlan.model_validate_json((FIXTURE / "response.json").read_bytes())


def test_actual_saved_response_replays_through_production_plan_validation():
    assert hashlib.sha256((FIXTURE / "request.json").read_bytes()).hexdigest() == REQUEST_HASH
    assert hashlib.sha256((FIXTURE / "response.json").read_bytes()).hexdigest() == RESPONSE_HASH
    request, plan = preserved()
    config = Configuration()
    config.acquisition.scope = AcquisitionScope.model_validate(request["context"]["scope"])
    acquisition = EvidenceAcquisition(
        SimpleNamespace(config=config), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    )
    acquisition.requirements = request["context"]["requirements"]
    with pytest.raises(
        SemanticValidationError, match="Plan omitted required languages"
    ) as rejected:
        acquisition.validate_plan(plan)
    assert rejected.value.validation_details == {
        "field": "languages",
        "actual": ["Hungarian", "Romanian", "English"],
        "expected": ["hu", "ro", "en"],
    }
    # The correction continues to reject the original output; no alias acceptance.
    assert plan.languages == ["Hungarian", "Romanian", "English"]
    assert all(set(q.requirement_ids) <= set(acquisition.requirements) for q in plan.queries)


def test_query_failures_identify_exact_nested_fields_without_relaxing_scope():
    request, plan = preserved()
    scope = AcquisitionScope.model_validate(request["context"]["scope"])
    requirements = request["context"]["requirements"]
    plan.languages = scope.languages
    with pytest.raises(SemanticValidationError) as rejected:
        validate_search_plan(plan, scope, requirements)
    assert rejected.value.validation_details == {
        "field": "queries[0].language",
        "actual": "English",
        "expected": ["hu", "ro", "en"],
    }
    plan.queries[0].language = "en"
    with pytest.raises(SemanticValidationError) as rejected:
        validate_search_plan(plan, scope, requirements)
    assert rejected.value.validation_details == {
        "field": "queries[0].jurisdiction",
        "actual": "European Union; cross-border Hungary and Romania",
        "expected": ["Hungary", "Romania"],
    }
    contract = search_contract(scope, requirements, request["context"]["query_limit"])
    assert contract["language_values"] == ["hu", "ro", "en"]
    assert contract["jurisdiction_values"] == ["Hungary", "Romania"]
    assert contract["query_limit"] == 8 and "completion" in contract["requirement_ids"]


def test_legacy_diagnostics_replay_saved_artifacts_without_mutating_history(tmp_path):
    request, _ = preserved()
    project_id, task_id = uuid.uuid4(), uuid.uuid4()
    store = DocumentStore(tmp_path)
    request_hash, request_path = store.put(project_id, (FIXTURE / "request.json").read_bytes())
    response_hash, response_path = store.put(project_id, (FIXTURE / "response.json").read_bytes())
    execution = AgentExecution(
        project_id=project_id,
        task_id=task_id,
        run_id=uuid.uuid4(),
        operation_key=f"{task_id}:acquisition:plan",
        agent="acquisition_planner",
        status="failed",
        error="OperationValidationError",
        provenance={
            "request_artifact": {"location": request_path, "content_hash": request_hash},
            "failure": {
                "category": "source_reference_validation",
                "error_type": "ValueError",
                "output_artifact": {"location": response_path, "content_hash": response_hash},
            },
        },
    )
    before = json.dumps(execution.provenance, sort_keys=True)
    failure = execution_failure(execution, tmp_path)
    assert failure["stage"] == "acquisition:plan"
    assert failure["category"] == "search_plan_validation"
    assert failure["recorded_category"] == "source_reference_validation"
    assert failure["validation"]["field"] == "languages"
    assert failure["validation"]["expected"] == request["context"]["scope"]["languages"]
    assert "actual=" in failure["message"]
    assert json.dumps(execution.provenance, sort_keys=True) == before


async def test_saved_bad_plan_recovers_same_task_and_snapshot_with_recorded_sdk(
    database, project, settings
):
    with patch.dict(
        "os.environ", {"ARE_OFFLINE_MODEL_KEY": "offline", "ARE_OFFLINE_SEARCH_KEY": "offline"}
    ):
        engine, rec, run, task = await seed_native(database, project, settings)
        engine.config.workflow.research_only = True
        engine.config.limits.task_cost = 5
        async with database.transaction() as session:
            row = await session.get(ResearchRun, run.id)
            row.settings = engine.config.model_dump(mode="json")
            row.config_hash = engine.config.fingerprint()
            row_task = await session.get(ResearchTask, task.id)
            row_task.provenance = {**row_task.provenance, "approved_allocation": "5"}
        rejected = {"done": False}

        def response(request):
            recorded = rec.model_response(request)
            name = json.loads(request.content)["response_format"]["json_schema"]["name"]
            if name == "SearchPlan" and not rejected["done"]:
                rejected["done"] = True
                body = recorded.json()
                body["choices"][0]["message"]["content"] = (FIXTURE / "response.json").read_text()
                return httpx.Response(200, json=body, request=request)
            return recorded

        engine.agents.transport = httpx.MockTransport(response)
        await engine.invoke(run.id)
        before = await project_snapshot(database, project.id)
        failed = next(e for e in before["execution_history"] if e["agent"] == "acquisition_planner")
        assert failed["status"] == "failed" and not rec.searches and not rec.fetches
        assert failed["provenance"]["failure"]["stage"] == "acquisition:plan"
        assert failed["provenance"]["failure"]["validation"]["field"] == "languages"
        artifact = next(
            a for a in before["artifacts"] if a["kind"] == "acquisition_rejected_output"
        )
        assert artifact["content_hash"] == RESPONSE_HASH
        snapshot = next(
            e for e in before["execution_history"] if e["agent"] == "acquisition_snapshot"
        )
        report = await run_diagnostics(database, run.id, artifact_dir=settings.artifact_dir)
        error = next(e for e in report["executions"] if e["id"] == failed["id"])
        assert error["output_artifact"]["content_hash"] == RESPONSE_HASH
        assert error["failure"]["stage"] == "acquisition:plan"
        preview = await recover_acquisition(engine, run.id, task.id)
        assert not preview["applied"] and preview["wave_preserved"] == 1
        task_budget = next(b for b in before["budgets"] if b["scope"] == "task")
        assert Decimal(preview["recovery_allocation_usd"]) == Decimal("5") - Decimal(
            task_budget["spent"]
        )
        await recover_acquisition(engine, run.id, task.id, apply=True, allow_paid=True)
        after = await project_snapshot(database, project.id)
        assert len(after["runs"]) == len(after["tasks"]) == 1
        assert next(t for t in after["tasks"] if t["id"] == str(task.id))["status"] == "completed"
        assert after["runs"][0]["wave"] == 1 and after["tasks"][0]["attempt_count"] == 1
        assert next(e for e in after["execution_history"] if e["id"] == snapshot["id"]) == snapshot
        assert all(
            next(u for u in after["usage"] if u["id"] == old["id"]) == old
            for old in before["usage"]
        )
        calls = [c for c in rec.model_calls if c["schema"] == "SearchPlan"]
        assert len(calls) == 2
        assert (
            calls[1]["context"]["previous_validation_failure"]["validation"]["field"] == "languages"
        )
        assert "search_contract" in calls[0]["context"] and "search_contract" in calls[1]["context"]
        assert all(
            "search_contract" in c["context"]
            for c in rec.model_calls
            if c["schema"] == "CoverageAssessment"
        )
        assert (
            hashlib.sha256(
                await asyncio.to_thread(Path(artifact["location"]).read_bytes)
            ).hexdigest()
            == RESPONSE_HASH
        )
        assert not after["decisions"]
        assert (
            next(b for b in after["budgets"] if b["scope"] == "task")["limit"]
            == task_budget["limit"]
        )
