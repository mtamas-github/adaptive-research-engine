from __future__ import annotations

import json
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from research_engine.acquisition_config import AcquisitionConfig, AcquisitionScope, SourcePermission
from research_engine.agents.acquisition_extraction_v2 import ExtractionChoices
from research_engine.config import Configuration
from research_engine.db.models import Claim, Evidence, SourcePassage
from research_engine.services.acquisition_extraction_v2 import (
    ExtractionV2Mixin,
    bind_extraction,
    compact_passages,
    pack_passages,
)
from research_engine.services.acquisition_store import digest, save_document
from research_engine.workers.synthetic import SyntheticWorker
from research_engine.workflow.engine import Engine


def passage(text="A rögzített állítás. Declarație înregistrată. Original fact."):
    return SourcePassage(
        id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        source_id=uuid.uuid4(),
        acquisition_document_id=uuid.uuid4(),
        text=text,
        content_hash=digest(text),
        locator="characters 0:" + str(len(text)),
        start_offset=0,
        end_offset=len(text),
        provenance={"origin": "external", "retention": "permitted"},
    )


def response(rows, *, bad_requirement=False, overflow=False, incomplete=False):
    return ExtractionChoices.model_validate(
        {
            "claims": [
                {
                    "text": f"Recorded claim {i}",
                    "kind": "direct",
                    "requirement_ids": [
                        "invented" if bad_requirement and i == len(rows) - 1 else "r"
                    ],
                    "applicable_jurisdictions": ["Hungary"],
                    "legal_origin": "European Union",
                    "time_period": "recorded period",
                    "units": None,
                    "denominator": None,
                    "references": [{"passage_id": str(row.id), "stance": "supporting"}],
                }
                for i, row in enumerate(rows)
            ],
            "passages": [
                {
                    "passage_id": str(row.id),
                    "languages": ["hu", "ro", "en"],
                    "material": True,
                    "status": "incomplete" if incomplete else "complete",
                    "rationale": "Recorded multilingual passage",
                }
                for row in rows
            ],
            "overflow": overflow,
            "unresolved_questions": [],
        }
    )


def test_model_chooses_ids_and_application_binds_exact_retained_multilingual_original():
    row = passage()
    value = response([row])
    assert "excerpt" not in value.model_dump_json()
    accepted, outcomes, errors, blocked = bind_extraction(
        value, {str(row.id): row}, {"r"}, {"Hungary"}
    )
    assert not errors and not blocked and len(outcomes) == 1
    reference = accepted[0][0].references[0]
    assert reference.excerpt == row.text
    assert reference.source_id == str(row.source_id)
    assert reference.document_id == str(row.acquisition_document_id)


def test_mixed_claims_keep_valid_claim_and_precise_invalid_item_feedback():
    first, second = passage(), passage("Another original")
    value = response([first, second], bad_requirement=True)
    accepted, _, errors, blocked = bind_extraction(
        value, {str(p.id): p for p in [first, second]}, {"r"}, {"Hungary"}
    )
    assert len(accepted) == 1
    assert errors[0]["field"] == "claims[1].requirement_ids"
    assert errors[0]["actual"] == ["invented"]
    assert errors[0]["expected"] == ["r"]
    assert blocked == {str(second.id)}


def test_withheld_or_changed_text_cannot_bind_as_original_evidence():
    row = passage()
    value = response([row])
    row.text = None
    with pytest.raises(ValueError, match="integrity"):
        bind_extraction(value, {str(row.id): row}, {"r"}, {"Hungary"})
    row.text = "An altered original"
    with pytest.raises(ValueError, match="integrity"):
        bind_extraction(value, {str(row.id): row}, {"r"}, {"Hungary"})


def test_compact_packing_preserves_all_text_and_deduplicates_policy_metadata():
    rows = [passage("A" * 2400) for _ in range(583)]
    shared_id, document_id = uuid.uuid4(), uuid.uuid4()
    for row in rows:
        row.source_id, row.acquisition_document_id = shared_id, document_id
    source = SimpleNamespace(
        id=shared_id,
        canonical_url="https://fixture.example.org/source",
        title="Fixture",
        published_at=None,
        provenance={"authority": "primary", "permission": "X" * 12000},
    )
    packed = pack_passages(rows, {shared_id: source}, 28000)
    assert sum(map(len, packed)) == 583
    assert [p.id for batch in packed for p in batch] == [p.id for p in rows]
    assert all(
        len(json.dumps(compact_passages(batch, {shared_id: source}), ensure_ascii=False)) <= 28000
        for batch in packed
    )
    assert all(
        len(compact_passages(batch, {shared_id: source})["documents"]) == 1 for batch in packed
    )
    assert len(packed) < 65


async def test_partial_persistence_is_idempotent_and_never_marks_failed_passage_complete(
    database, project, settings
):
    engine = Engine(database, settings, Configuration(), SyntheticWorker(), None)
    receipt = await save_document(
        engine,
        project.id,
        "https://fixture.example.org/original",
        "Authored fixture",
        b"A" * 200 + b"B" * 200,
        AcquisitionConfig(
            passage_chars=200,
            batch_chars=1000,
            permissions=[
                SourcePermission(
                    domain="fixture.example.org",
                    full_document=True,
                    permission_basis="Authored test fixture",
                    authority="primary",
                )
            ],
        ),
    )
    async with database.transaction() as session:
        rows = list(
            await session.scalars(
                select(SourcePassage)
                .where(SourcePassage.acquisition_document_id == uuid.UUID(receipt.document_id))
                .order_by(SourcePassage.start_offset)
            )
        )
    from research_engine.services.tasks import TaskRepository

    async with database.transaction() as session:
        task, _ = await TaskRepository(session, project.id).add("V2 partial extraction fixture")
    run = await engine.create_run(project.id, mode="synthetic")
    harness = ExtractionV2Mixin()
    harness.engine, harness.project_id, harness.run_id, harness.task_id = (
        engine,
        project.id,
        run.id,
        task.id,
    )
    harness.config = AcquisitionConfig(scope=AcquisitionScope(jurisdictions=["Hungary"]))
    harness.requirements, harness.processed = {"r": "Recorded requirement"}, set()
    value = response(rows, bad_requirement=True)
    allowed = {str(p.id): p for p in rows}
    completed = await harness._persist_choices_v2(value, allowed)
    assert completed == {str(rows[0].id)} and harness.processed == completed
    await harness._persist_choices_v2(value, allowed)
    async with database.transaction() as session:
        claims = list(await session.scalars(select(Claim).where(Claim.task_id == task.id)))
        evidence = list(
            await session.scalars(
                select(Evidence).where(Evidence.claim_id.in_([c.id for c in claims]))
            )
        )
        pending = await session.get(SourcePassage, rows[1].id)
        assert len(claims) == len(evidence) == 1
        assert claims[0].status == evidence[0].verification_status == "unsupported"
        assert evidence[0].excerpt == "A" * 200
        assert pending.provenance["processing_v2"]["status"] == "pending"


async def test_overflow_preserves_claims_but_does_not_grant_completion(database, project, settings):
    engine = Engine(database, settings, Configuration(), SyntheticWorker(), None)
    receipt = await save_document(
        engine,
        project.id,
        "https://fixture.example.org/overflow",
        "Authored fixture",
        b"A" * 200,
        AcquisitionConfig(
            permissions=[
                SourcePermission(
                    domain="fixture.example.org",
                    full_document=True,
                    permission_basis="Authored fixture",
                )
            ]
        ),
    )
    async with database.transaction() as session:
        row = await session.get(SourcePassage, uuid.UUID(receipt.passage_ids[0]))
        from research_engine.services.tasks import TaskRepository

        task, _ = await TaskRepository(session, project.id).add("V2 overflow fixture")
    run = await engine.create_run(project.id, mode="synthetic")
    harness = ExtractionV2Mixin()
    harness.engine, harness.project_id, harness.run_id, harness.task_id = (
        engine,
        project.id,
        run.id,
        task.id,
    )
    harness.config = AcquisitionConfig(scope=AcquisitionScope(jurisdictions=["Hungary"]))
    harness.requirements, harness.processed = {"r": "Recorded requirement"}, set()
    completed = await harness._persist_choices_v2(
        response([row], overflow=True), {str(row.id): row}
    )
    assert not completed and not harness.processed
    async with database.transaction() as session:
        assert len(list(await session.scalars(select(Claim).where(Claim.task_id == task.id)))) == 1
        original = await session.get(SourcePassage, row.id)
        assert original.provenance["processing_v2"]["status"] == "pending"


async def test_processing_completion_is_scoped_to_task_and_epoch(database, project, settings):
    engine = Engine(database, settings, Configuration(), SyntheticWorker(), None)
    receipt = await save_document(
        engine,
        project.id,
        "https://fixture.example.org/shared",
        "Authored fixture",
        b"A" * 200,
        AcquisitionConfig(
            permissions=[
                SourcePermission(
                    domain="fixture.example.org",
                    full_document=True,
                    permission_basis="Authored fixture",
                )
            ]
        ),
    )
    from research_engine.services.tasks import TaskRepository

    async with database.transaction() as session:
        first, _ = await TaskRepository(session, project.id).add("First scoped investigation")
        second, _ = await TaskRepository(session, project.id).add(
            "Second different scoped question"
        )
        row = await session.get(SourcePassage, uuid.UUID(receipt.passage_ids[0]))
    run = await engine.create_run(project.id, mode="synthetic")
    harness = ExtractionV2Mixin()
    harness.engine, harness.project_id, harness.run_id, harness.task_id = (
        engine,
        project.id,
        run.id,
        first.id,
    )
    harness.config = AcquisitionConfig(scope=AcquisitionScope(jurisdictions=["Hungary"]))
    harness.requirements, harness.processed, harness.documents = (
        {"r": "Recorded requirement"},
        set(),
        {"fixture": receipt},
    )
    await harness._persist_choices_v2(response([row]), {str(row.id): row})
    first_scope = harness._processing_scope_v2()
    harness.task_id, harness.processed = second.id, set()
    await harness.restore_processing_v2()
    assert not harness.processed
    await harness._persist_choices_v2(response([row], overflow=True), {str(row.id): row})
    async with database.transaction() as session:
        stored = await session.get(SourcePassage, row.id)
        states = stored.provenance["processing_v2_by_scope"]
        assert states[first_scope]["status"] == "complete"
        assert states[harness._processing_scope_v2()]["status"] == "pending"
    harness.task_id, harness.processed = first.id, set()
    await harness.restore_processing_v2()
    assert harness.processed == {str(row.id)}


async def test_v2_restore_requires_cached_imported_registry_before_replaying_batches(
    database, project, settings
):
    """Imported V2 references cannot be restored from web-search receipts alone."""
    from research_engine.db.models import AgentExecution
    from research_engine.services.tasks import TaskRepository

    engine = Engine(database, settings, Configuration(), SyntheticWorker(), None)
    raw = b"Recorded imported background."
    receipt = await save_document(
        engine,
        project.id,
        "https://documents.invalid/" + digest(raw),
        "Imported fixture",
        raw,
        AcquisitionConfig(),
        origin="imported",
    )
    async with database.transaction() as session:
        row = await session.get(SourcePassage, uuid.UUID(receipt.passage_ids[0]))
        task, _ = await TaskRepository(session, project.id).add(
            "Imported extraction recovery fixture"
        )
    run = await engine.create_run(project.id, mode="synthetic")
    request_hash, request_location = engine.artifacts.put(
        project.id, json.dumps({"context": {"passages": [{"passage_id": str(row.id)}]}}).encode()
    )
    async with database.transaction() as session:
        session.add(
            AgentExecution(
                project_id=project.id,
                run_id=run.id,
                task_id=task.id,
                agent="acquisition_extractor",
                operation_key=f"{task.id}:acquisition:extract-v2:fixture",
                status="completed",
                output=response([row]).model_dump(mode="json"),
                provenance={
                    "request_artifact": {"location": request_location, "content_hash": request_hash}
                },
            )
        )
    harness = ExtractionV2Mixin()
    harness.engine, harness.project_id, harness.run_id, harness.task_id = (
        engine,
        project.id,
        run.id,
        task.id,
    )
    harness.config = AcquisitionConfig(scope=AcquisitionScope(jurisdictions=["Hungary"]))
    harness.requirements, harness.processed, harness.documents = (
        {"r": "Recorded requirement"},
        set(),
        {},
    )
    # Fail closed rather than loading arbitrary SQL rows outside the acquisition registry.
    with pytest.raises(ValueError, match="withheld or missing"):
        await harness.restore_processing_v2()
    # Root controller restores these cached imported receipts before this stage.
    harness.documents = {"imported": receipt}
    await harness.restore_processing_v2()
    assert harness.processed == {str(row.id)}
    await harness.verify()
    async with database.transaction() as session:
        claim = await session.scalar(select(Claim).where(Claim.task_id == task.id))
        evidence = await session.scalar(select(Evidence).where(Evidence.claim_id == claim.id))
        assert evidence.verification_status == "unsupported"
        assert evidence.provenance["verification_processing"] == "completed"
