"""Canonical linked attempts reuse originals; no provider/network is contacted."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace as N

import pytest
from sqlalchemy import select
from test_acquisition_controller import controller as controller
from test_acquisition_controller import query

from research_engine.agents.evidence import (
    ClaimChoice,
    ExtractionChoices,
    PassageOutcome,
    ReferenceChoice,
    VerificationChoices,
)
from research_engine.db.models import (
    AgentExecution,
    Claim,
    Evidence,
    ResearchRun,
    ResearchTask,
    SourcePassage,
)
from research_engine.project_config import ProjectResearchConfig
from research_engine.services import acquisition, evidence
from research_engine.services.acquisition import EvidenceAcquisition
from research_engine.services.document_text import ProvenanceViolation
from research_engine.services.tasks import TaskRepository


@pytest.fixture
async def continuation(controller):
    source = controller
    source.config.batch_chars = 20000
    source.engine.config.acquisition = source.config.model_copy(deep=True)
    source.engine.config.agents.update({"acquisition_extractor": "fixture", "verifier": "fixture"})
    source.config_hash = source.engine.config.fingerprint()
    pc = ProjectResearchConfig()
    brief = {
        "question": "Canonical offline fixture question",
        "completion_criteria": "Resolve the recorded facts",
        "evidence_requirements": ["Recorded facts", "Recorded scope"],
    }

    async def retrieve(url):
        return N(
            content=("Header 2024–2025. Magyar eredeti adat. " * 600).encode(),
            final_url=url,
            license_urls=[],
            redirects=[],
            media_type="text/plain",
        )

    source.engine.acquisition_retriever.retrieve_document = retrieve
    await source.load_inputs(brief, [], pc)
    await source.search(query())
    await source.acquire("https://fixture.example.org/original", "Offline original")
    rows, _ = await evidence._load_passages(source)
    assert len(rows) >= 10
    selected, context = rows[2:8], rows[:2]
    original_choices = ExtractionChoices(
        claims=[
            ClaimChoice(
                text=f"SIMULATED historical context fact {p.id}",
                kind="direct",
                requirement_ids=["req-1"],
                applicable_jurisdictions=["Fixture"],
                legal_origin=None,
                time_period="2025",
                units=None,
                denominator=None,
                references=[ReferenceChoice(passage_id=str(p.id), stance="supporting")],
            )
            for p in context
        ],
        passages=[
            PassageOutcome(
                passage_id=str(p.id),
                languages=["hu"],
                material=True,
                status="complete",
                rationale="SIMULATED historical complete original",
            )
            for p in context
        ],
        overflow=False,
        unresolved_questions=[],
    )
    await evidence._persist_choices(source, original_choices, {str(p.id): p for p in context})
    # Legitimate completed extraction states are preserved as source-task states.
    async with source.engine.db.transaction() as session:
        previous_links = list(
            await session.scalars(
                select(Evidence)
                .where(Evidence.project_id == source.project_id)
                .order_by(Evidence.id)
            )
        )
        for link, status in zip(previous_links, ("verified", "unsupported"), strict=True):
            link.verification_status = status
            link.provenance = {
                **link.provenance,
                "verification_processing": "completed",
                "verification": {"rationale": "SIMULATED historical verdict, never replaced"},
            }
        for p in context:
            row = await session.get(SourcePassage, p.id)
            row.provenance = {
                **row.provenance,
                "processing_v2_by_scope": {
                    evidence._scope(source): {
                        "status": "complete",
                        "run_id": str(source.run_id),
                        "task_id": str(source.task_id),
                    }
                },
            }
        old = await session.get(ResearchTask, source.task_id)
        old.status = "blocked"
        old.provenance = {**old.provenance, "run_id": str(source.run_id)}
        retry = await TaskRepository(session, source.project_id).retry(
            old.id, "Reviewed retained-only continuation", Decimal("0.7")
        )
        metadata = {
            "source_run_id": str(source.run_id),
            "source_task_ids": [str(source.task_id)],
            "source_config_hash": source.config_hash,
            "passage_ids": [str(p.id) for p in selected],
            "context_passage_ids": [str(p.id) for p in context],
            "existing_evidence_ids": [],
            "retained_only": True,
        }
        retry.provenance = {
            **retry.provenance,
            "run_id": str(source.run_id),
            "research_continuation": metadata,
        }
        run = await session.get(ResearchRun, source.run_id)
        old_settings = source.engine.config.model_dump(mode="json")
        run.provenance = {
            "execution_protocol": acquisition.PROTOCOL,
            "resource_revisions": [
                {"source_config_hash": source.config_hash, "source_settings": old_settings}
            ],
        }
        retry_id = retry.id
    source.engine.config = source.engine.config.model_copy(deep=True)
    source.engine.config.research.timeout += 600
    source.engine.config.acquisition.max_model_calls += 6
    c = EvidenceAcquisition(source.engine, source.project_id, source.run_id, retry_id)
    return c, source, selected, context, rows, brief, pc


async def test_reuses_receipts_without_replaying_or_dispatching_and_preserves_pending(continuation):
    c, source, selected, context, rows, brief, pc = continuation
    await c.load_inputs(brief, [], pc)
    await c.restore()
    await evidence.restore_processing(c)
    assert c.documents == source.documents and c.queries == source.queries
    assert len(c.search_uses) == 1
    assert c.processed == {str(p.id) for p in context}
    assert not ({str(p.id) for p in rows[2:]} & c.processed)
    async with c.engine.db.transaction() as session:
        inherited = list(
            await session.scalars(select(AgentExecution).where(AgentExecution.task_id == c.task_id))
        )
        assert [o.agent for o in inherited] == ["acquisition_snapshot"]
    with pytest.raises(PermissionError, match="search is not authorized"):
        await c.search(query())
    with pytest.raises(PermissionError, match="retrieval is not authorized"):
        await c.acquire("https://fixture.example.org/another", "Unauthorized")


async def test_canonical_run_processes_exact_selection_then_verifies_and_reassesses(
    continuation, monkeypatch
):
    c, source, selected, context, rows, brief, pc = continuation
    calls = []

    async def model(project_id, run_id, task_id, key, role, schema, request, **kwargs):
        calls.append((role, request))
        if schema is ExtractionChoices:
            mains = {p["passage_id"] for p in request["passages"]}
            assert mains == {str(p.id) for p in selected}
            assert {str(p.id) for p in context} <= set(request["adjacent_passages"])
            value = ExtractionChoices(
                claims=[
                    ClaimChoice(
                        text=f"SIMULATED recorded fact {p.id}",
                        kind="direct",
                        requirement_ids=["req-1", "req-2"],
                        applicable_jurisdictions=["Fixture"],
                        legal_origin=None,
                        time_period="2025",
                        units=None,
                        denominator=None,
                        references=[ReferenceChoice(passage_id=str(p.id), stance="supporting")],
                    )
                    for p in selected
                ],
                passages=[
                    PassageOutcome(
                        passage_id=str(p.id),
                        languages=["hu"],
                        material=True,
                        status="complete",
                        rationale="SIMULATED complete retained passage",
                    )
                    for p in selected
                ],
                overflow=False,
                unresolved_questions=[],
            )
        else:
            assert schema is VerificationChoices
            assert len(request["evidence"]) == 6
            # Model verdicts remain explicitly simulated; production findings are untouched.
            value = VerificationChoices.model_validate(
                {
                    "verdicts": [
                        {
                            "evidence_id": e["evidence_id"],
                            "supported": True,
                            "jurisdiction_matches": True,
                            "scope_matches": True,
                            "time_matches": True,
                            "original_source": True,
                            "applicable_jurisdictions": ["Fixture"],
                            "rationale": "SIMULATED offline original support",
                        }
                        for e in request["evidence"]
                    ]
                }
            )
        kwargs["validate"](value)
        return value

    c.engine.agent = model

    async def assess(controller, project_config, **kwargs):
        assert [role for role, _ in calls] == ["acquisition_extractor", "verifier"]
        return {
            "complete": True,
            "criteria_satisfied": True,
            "requirements": [{"requirement_id": key, "satisfied": True} for key in c.requirements],
        }

    async def report(controller, coverage):
        return "SIMULATED offline canonical report"

    async def review(*args, **kwargs):
        return {"reviews": []}

    monkeypatch.setattr(acquisition.answers, "assess_questions", assess)
    monkeypatch.setattr(acquisition.answers, "render_answer_report", report)
    monkeypatch.setattr(acquisition.answers, "review_material_conclusions", review)
    outcome = await c.run(brief, [], pc)
    assert outcome.complete, outcome.coverage
    assert c.processed == {str(p.id) for p in [*selected, *context]}
    async with c.engine.db.transaction() as session:
        assert (
            len(list(await session.scalars(select(Claim).where(Claim.task_id == c.task_id)))) == 6
        )
        # Original source task and its passage states have not been rewritten.
        for p in context:
            row = await session.get(SourcePassage, p.id)
            assert evidence._scope(source) in row.provenance["processing_v2_by_scope"]
            assert evidence._scope(c) not in row.provenance["processing_v2_by_scope"]
        links = list(
            await session.scalars(select(Evidence).where(Evidence.project_id == c.project_id))
        )
        assert len(links) == 8
        old_links = [
            e
            for e in links
            if e.provenance.get("verification", {}).get("rationale")
            == "SIMULATED historical verdict, never replaced"
        ]
        assert sorted(e.verification_status for e in old_links) == ["unsupported", "verified"]
        assert all(e.verification_status == "verified" for e in links if e not in old_links)


async def test_continuation_rejects_changed_operational_model(continuation):
    c, _, _, _, _, brief, pc = continuation
    c.engine.config.models["fixture"].model = "different-model"
    c.config_hash = c.engine.config.fingerprint()
    await c.load_inputs(brief, [], pc)
    with pytest.raises(ProvenanceViolation, match="operational configuration: models"):
        await c.restore()


async def test_continuation_rejects_corrupt_original_bytes(continuation):
    c, _, _, _, _, brief, pc = continuation
    await c.load_inputs(brief, [], pc)
    originals = [p for p in (c.engine.documents.root / str(c.project_id)).rglob("*") if p.is_file()]
    assert len(originals) == 1
    originals[0].write_bytes(b"tampered isolated test original")
    with pytest.raises(ValueError, match="Document hash mismatch"):
        await c.restore()


async def test_continuation_rejects_changed_receipt_source_identity(continuation):
    c, source, _, _, _, brief, pc = continuation
    await c.load_inputs(brief, [], pc)
    async with c.engine.db.transaction() as session:
        receipt = await session.scalar(
            select(AgentExecution).where(
                AgentExecution.task_id == source.task_id,
                AgentExecution.agent == "acquisition_fetch",
            )
        )
        receipt.output = {**receipt.output, "source_id": str(c.task_id)}
    with pytest.raises(ProvenanceViolation, match="document identity"):
        await c.restore()


def test_explicit_nonadjacent_context_never_becomes_bound_or_processed():
    import uuid

    document, source = uuid.uuid4(), uuid.uuid4()

    def p(text, start):
        from research_engine.services.acquisition_store import digest

        return N(
            id=uuid.uuid4(),
            acquisition_document_id=document,
            source_id=source,
            text=text,
            start_offset=start,
            end_offset=start + len(text),
            content_hash=digest(text),
            locator="recorded",
            provenance={},
        )

    header, body, unrelated = (
        p("Header 2008–2025", 0),
        p("Selected rental observations", 8000),
        p("Unselected", 16000),
    )
    request = {}
    evidence.add_adjacent_context(
        request, [body], [header, body, unrelated], 10000, context_passage_ids={str(header.id)}
    )
    assert set(request["adjacent_passages"]) == {str(header.id)}
    assert request["adjacent_passages"][str(header.id)]["context_only"] is True
    header.text = "corrupted"
    with pytest.raises(ValueError, match="integrity"):
        evidence.add_adjacent_context(
            {}, [body], [header, body], 10000, context_passage_ids={str(header.id)}
        )
