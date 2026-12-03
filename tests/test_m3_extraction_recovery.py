"""Actual M3 rejection: retained-ID binding, targeted repair and unpaid salvage.

The recorded model output is never modified in its fixture. Deliberately malformed
copies are explicitly labelled below and never become live research findings.
"""

from __future__ import annotations

import copy
import hashlib
import json
import uuid
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace as N

import pytest
from sqlalchemy import DateTime, select

from research_engine.acquisition_config import AcquisitionConfig, AcquisitionScope
from research_engine.agents.evidence import ExtractionChoices, ReferenceChoice
from research_engine.db.models import (
    AcquisitionDocument,
    AgentExecution,
    Claim,
    Evidence,
    ResearchRun,
    Source,
    SourcePassage,
)
from research_engine.providers.diagnostics import ApplicationContextError, SemanticValidationError
from research_engine.services import evidence
from research_engine.services.document_text import ProvenanceViolation
from research_engine.services.documents import DocumentStore
from research_engine.services.tasks import TaskRepository

FIXTURES = Path(__file__).parent / "fixtures/m3-extraction-repair"


def recorded():
    context = json.loads((FIXTURES / "original-request.json").read_text())["context"]
    corpus = json.loads((FIXTURES / "retained-corpus.json").read_text())
    rows = {r["id"]: SourcePassage(**r) for r in corpus["passages"]}
    mains = {r["passage_id"]: rows[r["passage_id"]] for r in context["passages"]}
    response = ExtractionChoices.model_validate_json(
        (FIXTURES / "rejected-response.json").read_bytes()
    )
    return context, rows, mains, response


def test_actual_saved_m3_response_has_original_rejected_scope_and_eight_valid_items():
    manifest = json.loads((FIXTURES / "manifest.json").read_text())
    for name, expected in manifest["sha256"].items():
        assert hashlib.sha256((FIXTURES / name).read_bytes()).hexdigest() == expected
    context, rows, main, value = recorded()
    bindings = evidence.extraction_reference_passages(context, main, rows)
    assert bindings.keys() == main.keys()  # Original historical contract is unchanged.
    valid, outcomes, errors, blocked = evidence.bind_extraction(
        value, main, set(context["requirements"]), {"Hungary"}, reference_passages=bindings
    )
    assert len(valid) == 8 and len(value.claims) == 9 and len(outcomes) == 10
    assert errors[0]["field"] == "claims[6].references[1].passage_id"
    assert errors[0]["actual"] == "188fa3b0-a186-47a6-bef5-7245a08a76bb"
    assert errors[0]["actual"] in context["adjacent_passages"]
    assert blocked <= main.keys()


def test_new_explicit_adjacent_contract_preserves_processing_main_scope_and_integrity():
    context, rows, main, value = recorded()
    context["referenceable_adjacent_passage_ids"] = list(context["adjacent_passages"])
    bindings = evidence.extraction_reference_passages(context, main, rows)
    valid, outcomes, errors, blocked = evidence.bind_extraction(
        value, main, set(context["requirements"]), {"Hungary"}, reference_passages=bindings
    )
    assert len(valid) == 9 and not errors and not blocked
    assert outcomes.keys() == main.keys()
    assert not (outcomes.keys() & context["adjacent_passages"].keys())
    # Citing context cannot claim that its remaining contents were processed.
    bad = value.model_copy(deep=True)
    bad.passages.append(
        bad.passages[0].model_copy(update={"passage_id": next(iter(context["adjacent_passages"]))})
    )
    _, _, errors, _ = evidence.bind_extraction(
        bad, main, set(context["requirements"]), {"Hungary"}, reference_passages=bindings
    )
    assert any(e["field"].startswith("passages[") for e in errors)
    altered = copy.deepcopy(context)
    identifier = next(iter(altered["referenceable_adjacent_passage_ids"]))
    altered["adjacent_passages"][identifier]["text"] += "changed"
    with pytest.raises(ProvenanceViolation, match="provenance"):
        evidence.extraction_reference_passages(altered, main, rows)
    rows[identifier].provenance = {"policy_scope_hold": {"reason": "Fixture permission hold"}}
    with pytest.raises(ProvenanceViolation, match="withheld"):
        evidence.extraction_reference_passages(context, main, rows)


def test_targeted_semantic_repair_uses_actual_rejected_items_and_merges_accepted_claims():
    context, rows, main, original = recorded()
    # Replay the ACTUAL historical main-only rejection; the adjacent reference is
    # replaced by an already valid main premise in this explicitly simulated repair.
    bindings = evidence.extraction_reference_passages(context, main, rows)
    captured = []
    validate, repair = evidence.extraction_callbacks(
        context, main, bindings, set(context["requirements"]), {"Hungary"}, captured
    )
    with pytest.raises(SemanticValidationError) as failure:
        validate(original)
    reduced = repair(original, failure.value.validation_details, 1)
    assert len(reduced["passages"]) == 1
    assert len(reduced["repair_items"]["claims"]) == 1
    assert reduced["repair_items"]["preserved_claims"] == 8
    assert "claims" not in reduced  # The eight accepted claims are not resubmitted.
    assert reduced["trusted_brief"] == context["trusted_brief"]
    assert reduced["requirements"] == context["requirements"]
    assert len(json.dumps(reduced, ensure_ascii=False)) < 60000 - 3000
    corrected = original.claims[6].model_copy(deep=True)
    corrected.references = [corrected.references[0]]
    target = reduced["passages"][0]["passage_id"]
    response = ExtractionChoices(
        claims=[corrected],
        passages=[p for p in original.passages if p.passage_id == target],
        overflow=False,
        unresolved_questions=original.unresolved_questions,
    )
    validate(response)
    assert len(response.claims) == 9 and len(response.passages) == 10
    assert len(captured[0].claims) == 8 and len(captured[1].claims) == 1
    accepted, _, errors, _ = evidence.bind_extraction(
        response, main, set(context["requirements"]), {"Hungary"}
    )
    assert len(accepted) == 9 and not errors
    # Original response remains unchanged, including its rejected reference.
    assert original.claims[6].references[1].passage_id in context["adjacent_passages"]


def test_targeted_repair_still_rejects_foreign_reference():
    context, rows, main, value = recorded()
    captured = []
    validate, repair = evidence.extraction_callbacks(
        context, main, main, set(context["requirements"]), {"Hungary"}, captured
    )
    with pytest.raises(SemanticValidationError):
        validate(value)
    reduced = repair(value, {}, 1)
    invalid = value.claims[6].model_copy(deep=True)
    invalid.references = [
        ReferenceChoice(passage_id="not-a-retained-reference", stance="supporting")
    ]
    reply = ExtractionChoices(
        claims=[invalid],
        passages=[
            p
            for p in value.passages
            if p.passage_id in {r["passage_id"] for r in reduced["passages"]}
        ],
        overflow=False,
        unresolved_questions=[],
    )
    with pytest.raises(SemanticValidationError):
        validate(reply)


def converted(model, row, project_id):
    value = copy.deepcopy(row)
    value["project_id"] = project_id
    for col in model.__table__.columns:
        item = value.get(col.name)
        if item is None:
            continue
        if isinstance(col.type, DateTime) and isinstance(item, str):
            value[col.name] = datetime.fromisoformat(item)
        elif getattr(col.type, "python_type", None) is uuid.UUID and isinstance(item, str):
            value[col.name] = uuid.UUID(item)
    return value


@pytest.fixture
async def persisted_m3(database, project, tmp_path, monkeypatch):
    context, _, _, value = recorded()
    corpus = json.loads((FIXTURES / "retained-corpus.json").read_text())
    store = DocumentStore(tmp_path / "artifacts")
    async with database.transaction() as session:
        for model, key in [
            (Source, "sources"),
            (AcquisitionDocument, "documents"),
            (SourcePassage, "passages"),
        ]:
            objects = [model(**converted(model, row, project.id)) for row in corpus[key]]
            session.add_all(objects)
            await session.flush()
        task, _ = await TaskRepository(session, project.id).add(
            "Actual M3 retained-response offline validation"
        )
        run = ResearchRun(
            project_id=project.id,
            status="review",
            mode="live",
            settings={},
            config_hash="offline-m3",
        )
        session.add(run)
        await session.flush()
        rows = list(
            await session.scalars(
                select(SourcePassage).where(SourcePassage.project_id == project.id)
            )
        )
        sources = {
            r.id: r
            for r in await session.scalars(select(Source).where(Source.project_id == project.id))
        }
        task_id, run_id = task.id, run.id
    c = N(
        project_id=project.id,
        run_id=run_id,
        task_id=task_id,
        epoch=None,
        knowledge_task_ids={task_id},
        processed=set(),
        requirements=context["requirements"],
        config=AcquisitionConfig(scope=AcquisitionScope(jurisdictions=["Hungary"])),
        engine=N(db=database, artifacts=store),
    )

    async def loaded(controller):
        assert controller is c
        return rows, sources

    monkeypatch.setattr(evidence, "_load_passages", loaded)
    return c, context, {str(p.id): p for p in rows}, value


async def test_historical_failed_output_none_salvages_eight_claims_idempotently(persisted_m3):
    c, context, rows, value = persisted_m3
    refs = {}
    for name in [
        "original-request.json",
        "failed-correction-request.json",
        "rejected-response.json",
    ]:
        hash_, location = c.engine.artifacts.put(c.project_id, (FIXTURES / name).read_bytes())
        refs[name] = {"location": location, "content_hash": hash_}
    async with c.engine.db.transaction() as session:
        op = AgentExecution(
            project_id=c.project_id,
            run_id=c.run_id,
            task_id=c.task_id,
            agent="acquisition_extractor",
            operation_key=f"{c.task_id}:acquisition:extract-v2:actual-m3-fixture",
            status="failed",
            error="ValueError",
            output=None,
            provenance={
                "original_request_artifact": refs["original-request.json"],
                "request_artifact": refs["failed-correction-request.json"],
                "rejected_outputs": [refs["rejected-response.json"]],
            },
        )
        session.add(op)
        await session.flush()
        op_id = op.id
        original_provenance = copy.deepcopy(op.provenance)
    for _ in range(2):
        await evidence.restore_processing(c)
    async with c.engine.db.transaction() as session:
        claims = list(await session.scalars(select(Claim).where(Claim.project_id == c.project_id)))
        links = list(
            await session.scalars(select(Evidence).where(Evidence.project_id == c.project_id))
        )
        op = await session.get(AgentExecution, op_id)
        assert len(claims) == 8 and all(v.status == "unsupported" for v in claims)
        assert links and all(v.verification_status == "unsupported" for v in links)
        assert op.output is None and op.status == "failed" and op.provenance == original_provenance
        passages = list(
            await session.scalars(
                select(SourcePassage).where(SourcePassage.project_id == c.project_id)
            )
        )
        assert not any(
            p.provenance.get("processing_v2", {}).get("status") == "complete" for p in passages
        )
    assert not c.processed


async def test_adjacent_evidence_persistence_never_marks_adjacent_processed(persisted_m3):
    c, context, rows, value = persisted_m3
    main = {p["passage_id"]: rows[p["passage_id"]] for p in context["passages"]}
    context["referenceable_adjacent_passage_ids"] = list(context["adjacent_passages"])
    refs = evidence.extraction_reference_passages(context, main, rows)
    completed = await evidence._persist_choices(c, value, main, reference_passages=refs)
    assert completed == main.keys() and c.processed == main.keys()
    async with c.engine.db.transaction() as session:
        links = list(
            await session.scalars(select(Evidence).where(Evidence.project_id == c.project_id))
        )
        adjacent = await session.get(
            SourcePassage, uuid.UUID("188fa3b0-a186-47a6-bef5-7245a08a76bb")
        )
        assert any(link.passage_id == adjacent.id for link in links)
        assert all(link.verification_status == "unsupported" for link in links)
        assert "processing_v2" not in adjacent.provenance


def test_overflow_cannot_inherit_complete_outcomes_through_targeted_repair():
    context, rows, main, value = recorded()
    value.overflow = True
    captured = []
    validate, repair = evidence.extraction_callbacks(
        context, main, main, set(context["requirements"]), {"Hungary"}, captured
    )
    with pytest.raises(SemanticValidationError):
        validate(value)
    assert repair(value, {}, 1) is None
    assert captured[0].overflow is True


async def test_correction_context_failure_salvages_valid_claims_and_defers_batch(
    persisted_m3,
):
    c, context, rows, original = persisted_m3
    c.config.batch_chars = 80000
    c.inputs = {"brief": context["trusted_brief"]}
    c.documents = {}
    c.limit_gaps = []
    c.engine.config = N(
        models={"fixture": N(max_context_chars=60000)},
        agents={"acquisition_extractor": "fixture"},
    )
    checkpoints = []

    async def checkpoint(kind, payload):
        checkpoints.append((kind, payload))

    c.checkpoint = checkpoint

    async def model(key, role, schema, request, *, validate, repair_context):
        # Clearly identified malformed copy of the actual M3 response. A foreign
        # reference remains invalid under the new explicit adjacent contract.
        malformed = original.model_copy(deep=True)
        malformed.claims[6].references[1].passage_id = "foreign-not-retained"
        with pytest.raises(SemanticValidationError):
            validate(malformed)
        error = ApplicationContextError("Repair context cannot fit", 60107, 60000)
        error.usage_metadata = {"validation_failure": {"category": "source_reference_validation"}}
        raise error

    c.model = model
    main_ids = {p["passage_id"] for p in context["passages"]}
    result = await evidence.extract(
        c, max_batches=1, passage_ids=main_ids, verification_max_groups=0
    )
    async with c.engine.db.transaction() as session:
        claims = list(await session.scalars(select(Claim).where(Claim.project_id == c.project_id)))
        links = list(
            await session.scalars(select(Evidence).where(Evidence.project_id == c.project_id))
        )
        assert len(claims) == 8
        assert all(claim.status == "unsupported" for claim in claims)
        assert all(link.verification_status == "unsupported" for link in links)
    assert not c.processed and result["pending_available"] == 10
    assert any(kind == "extraction_v2_pending" for kind, _ in checkpoints)
    assert not evidence.output_failure(ValueError("Arbitrary local infrastructure error"))
