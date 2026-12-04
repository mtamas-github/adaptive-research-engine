"""Recorded M3 failure: bounded application-side correction and truthful diagnostics."""

from __future__ import annotations

import copy
import json
import uuid
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select
from test_canonical_operations import response, seed

from research_engine.agents.evidence import ExtractionChoices, pack_references
from research_engine.config import Configuration, ModelProfile
from research_engine.db.models import AgentExecution, AuditEvent
from research_engine.providers.diagnostics import (
    ApplicationContextError,
    OperationValidationError,
    SemanticValidationError,
    failure_details,
)
from research_engine.providers.openai import StructuredProvider
from research_engine.services.evidence import output_failure
from research_engine.services.run_diagnostics import execution_failure, run_diagnostics

FIXTURE = Path(__file__).parent / "fixtures/m3-extraction-repair"


def fixture(name):
    return json.loads((FIXTURE / name).read_text())


def reject_recorded_reference(_):
    detail = fixture("operation.json")["provenance"]["validation_failure"]
    raise SemanticValidationError(
        "Extraction item validation failed",
        detail["validation"]["field"],
        detail["validation"]["actual"],
        detail["validation"]["expected"],
    )


async def test_recorded_oversized_correction_is_an_application_guard(monkeypatch):
    request = fixture("failed-correction-request.json")
    operation = fixture("operation.json")
    config = Configuration()
    config.models["recorded"] = ModelProfile.model_validate(
        operation["provenance"]["effective_settings"]
    )
    config.agents["acquisition_extractor"] = "recorded"
    calls = []

    def unexpected(request):
        calls.append(request)
        raise AssertionError("Application context guard must stop before HTTP")

    provider = StructuredProvider(config, transport=httpx.MockTransport(unexpected))
    context = {**request["context"], "_system_prompt": request["system_prompt"]}
    with pytest.raises(ApplicationContextError) as caught:
        await provider.generate("acquisition_extractor", context, ExtractionChoices)
    assert not calls
    assert not output_failure(caught.value)  # No model response exists to salvage.
    detail = failure_details(caught.value)
    assert detail["category"] == "application_context_limit"
    assert detail["actual_chars"] == 60107 and detail["maximum_chars"] == 60000
    assert "configured character limit" in detail["message"]


async def test_actual_m3_response_correction_stays_inside_existing_cap(
    database, project, settings, monkeypatch
):
    raw = fixture("rejected-response.json")
    request = fixture("original-request.json")
    calls = []

    def recorded(http_request):
        body = json.loads(http_request.content)
        calls.append(json.loads(body["messages"][-1]["content"].split("\n", 1)[1]))
        return response(http_request, raw)

    engine, run, task = await seed(database, project, settings, monkeypatch, recorded, retries=0)
    engine.config.agents["acquisition_extractor"] = "luna_low"
    engine.config.models["luna_low"].max_context_chars = 60000
    # Re-enter the identical exhausted key as ordinary recovery would.
    for _ in range(2):
        with pytest.raises(OperationValidationError):
            await engine.agent(
                project.id,
                run.id,
                task.id,
                "recorded-m3-packing",
                "acquisition_extractor",
                ExtractionChoices,
                request["context"],
                lossless=True,
                validate=reject_recorded_reference,
            )
    assert len(calls) == 3  # Original plus at most two bounded semantic corrections.
    assert all(len(json.dumps(body, ensure_ascii=False)) <= 60000 for body in calls)
    assert "correction" in calls[1]
    assert len(json.dumps(calls[1], ensure_ascii=False)) < 60107
    assert calls[1]["trusted_brief"] == calls[0]["trusted_brief"]
    assert calls[1]["passages"] == calls[0]["passages"]
    async with database.transaction() as session:
        execution = await session.scalar(
            select(AgentExecution).where(AgentExecution.run_id == run.id)
        )
        assert execution.error == "OperationValidationError"
        assert len(execution.provenance["usage_receipts"]) == 3
        assert len(execution.provenance["rejected_outputs"]) == 1
        assert execution.provenance["retry_policy"]["repair_used"] == 2


@pytest.mark.parametrize("referenceable_adjacent", [False, True])
async def test_original_m3_validation_survives_an_unfit_targeted_correction(
    database, project, settings, monkeypatch, referenceable_adjacent
):
    raw = fixture("rejected-response.json")
    request = fixture("original-request.json")
    calls = []

    def recorded(http_request):
        calls.append(http_request)
        return response(http_request, raw)

    engine, run, task = await seed(database, project, settings, monkeypatch, recorded, retries=0)
    engine.config.agents["acquisition_extractor"] = "luna_low"
    engine.config.models["luna_low"].max_context_chars = 60000

    def impossible(value, detail, attempt):
        assert [c.text for c in value.claims] == [c["text"] for c in raw["claims"]] and attempt == 1
        assert all(p.passage_id.startswith("unbound:") for p in value.passages)
        # A clearly identified oversized correction fixture, not research content.
        return {
            **copy.deepcopy(request["context"]),
            "essential_fixture": "x" * 61000,
            "referenceable_adjacent_passage_ids": list(request["context"]["adjacent_passages"])
            if referenceable_adjacent
            else [],
        }

    with pytest.raises(ApplicationContextError) as caught:
        await engine.agent(
            project.id,
            run.id,
            task.id,
            "recorded-m3-repair-blocked",
            "acquisition_extractor",
            ExtractionChoices,
            request["context"],
            lossless=True,
            validate=reject_recorded_reference,
            repair_context=impossible,
        )
    assert len(calls) == 1
    assert "Extraction item validation failed" in str(caught.value)
    assert "Semantic correction cannot fit" in str(caught.value)
    assert output_failure(caught.value)  # The original validated response can be salvaged.
    diagnostics = await run_diagnostics(database, run.id)
    detail = diagnostics["executions"][0]["failure"]
    assert detail["category"] == "source_reference_validation"
    assert detail["repair_blocker"]["category"] == "application_context_limit"
    assert detail["repair_blocker"]["actual_chars"] > 60000
    async with database.transaction() as session:
        execution = await session.scalar(
            select(AgentExecution).where(AgentExecution.run_id == run.id)
        )
        assert len(execution.provenance["usage_receipts"]) == 1
        assert execution.provenance["usage_complete"]
        assert execution.provenance["rejected_outputs"]
        ref = execution.provenance["request_artifact"]
        retained = json.loads(
            engine.artifacts.read(project.id, ref["location"], ref["content_hash"])
        )
        packed, _ = pack_references("acquisition_extractor", request["context"])
        assert retained["context"]["passages"] == packed["passages"]
        assert retained["context"]["trusted_brief"] == request["context"]["trusted_brief"]
        if referenceable_adjacent:
            assert set(
                retained["reference_bindings"].get(i, i)
                for i in retained["context"]["adjacent_passages"]
            ) == set(request["context"]["adjacent_passages"])
        else:
            assert retained["context"]["adjacent_passages"] == {}
            assert retained["context"]["adjacent_context_unavailable"]["passage_count"] > 0
        starts = list(
            await session.scalars(
                select(AuditEvent).where(
                    AuditEvent.run_id == run.id, AuditEvent.event == "provider_dispatch_started"
                )
            )
        )
        assert len(starts) == 1


def test_historical_m3_projection_retains_both_errors_without_rewriting_receipt(tmp_path):
    from research_engine.services.documents import DocumentStore

    row = fixture("operation.json")
    before = copy.deepcopy(row["provenance"])
    execution = AgentExecution(
        **row,
        project_id=uuid.UUID("f43d23ba-7b40-499f-9967-880c5157082e"),
        task_id=uuid.UUID("3662c526-ba55-4c13-9a77-0cf6dc365030"),
    )
    # The fixture stores UUIDs as strings; the storage API and diagnostic path
    # accept their textual identity without changing the historical receipt.
    original_ref = row["provenance"]["request_artifact"]
    request = (FIXTURE / "failed-correction-request.json").read_bytes()
    store = DocumentStore(tmp_path)
    digest, location = store.put(execution.project_id, request)
    execution.provenance = {
        **before,
        "request_artifact": {"location": location, "content_hash": digest},
    }
    expected_unchanged = copy.deepcopy(execution.provenance)
    detail = execution_failure(execution, tmp_path, context_limit=60000)
    assert detail["category"] == "source_reference_validation"
    assert detail["repair_blocker"]["category"] == "application_context_limit"
    assert detail["repair_blocker"]["actual_chars"] == 60107
    assert detail["terminal_error_type"] == "ValueError"
    assert execution.provenance == expected_unchanged
    assert row["provenance"] == before and original_ref == before["request_artifact"]


def test_only_explicitly_supplied_m3_passages_are_reference_targets():
    from research_engine.agents.evidence import resolve_references

    context = fixture("original-request.json")["context"]
    main = context["passages"][0]["passage_id"]
    neighbour = next(iter(context["adjacent_passages"]))
    packed, mapping = pack_references("acquisition_extractor", context)
    assert main in mapping.values() and neighbour not in mapping.values()
    decision = ExtractionChoices.model_validate(fixture("rejected-response.json"))
    # Known local label, wrong type, unbound UUID and absent label in one response.
    labels = [packed["passages"][0]["passage_id"], "E1", neighbour, "P99999"]
    decision.passages = [decision.passages[0].model_copy(update={"passage_id": i}) for i in labels]
    resolve_references(decision, mapping)
    assert [p.passage_id for p in decision.passages] == [
        main,
        *["unbound:" + i for i in labels[1:]],
    ]
    _, adjacent = pack_references(
        "acquisition_extractor", {**context, "referenceable_adjacent_passage_ids": [neighbour]}
    )
    assert neighbour in adjacent.values()
    with pytest.raises(ValueError, match="absent"):
        pack_references(
            "acquisition_extractor",
            {**context, "referenceable_adjacent_passage_ids": ["not-supplied"]},
        )
