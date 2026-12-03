"""Offline canonical processors: imperfect output, exact binding and concise answers."""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace as N

import pytest
from sqlalchemy import select

from research_engine.acquisition_config import AcquisitionConfig, AcquisitionScope
from research_engine.agents.acquisition import SearchQuery
from research_engine.agents.answers import QuestionAssessment, QuestionGap
from research_engine.agents.evidence import (
    ClaimChoice,
    ExtractionChoices,
    PassageOutcome,
    ReferenceChoice,
)
from research_engine.db.models import (
    AcquisitionDocument,
    Claim,
    Evidence,
    Finding,
    ResearchTask,
    Source,
    SourcePassage,
)
from research_engine.project_config import ProjectResearchConfig
from research_engine.services import answers, evidence
from research_engine.services.acquisition_store import digest
from research_engine.services.budgets import BudgetExhausted


def passage(text="Magyar és română: az eredeti feltétel 2026."):
    return N(
        id=uuid.uuid4(),
        source_id=uuid.uuid4(),
        acquisition_document_id=uuid.uuid4(),
        text=text,
        content_hash=digest(text),
        provenance={},
        locator="page 2",
    )


def choice(p, **updates):
    return ClaimChoice(
        text="SIMULATED original instrument statement",
        kind="direct",
        requirement_ids=["r"],
        applicable_jurisdictions=["Scope A"],
        legal_origin="Instrument A",
        time_period="2026",
        units=None,
        denominator=None,
        references=[ReferenceChoice(passage_id=str(p.id), stance="supporting")],
        **updates,
    )


def extraction(p, claims, *, overflow=False):
    return ExtractionChoices(
        claims=claims,
        passages=[
            PassageOutcome(
                passage_id=str(p.id),
                languages=["hu", "ro"],
                material=True,
                status="complete",
                rationale="SIMULATED material original",
            )
        ],
        overflow=overflow,
        unresolved_questions=[],
    )


def test_identifier_binding_preserves_exact_multilingual_text_and_invalid_item_separately():
    p = passage()
    valid = choice(p)
    invalid = valid.model_copy(
        update={"references": [ReferenceChoice(passage_id="unknown", stance="supporting")]}
    )
    accepted, outcomes, errors, blocked = evidence.bind_extraction(
        extraction(p, [valid, invalid]), {str(p.id): p}, {"r"}, {"Scope A"}
    )
    assert accepted == [valid] and len(errors) == 1 and blocked == {str(p.id)}
    assert outcomes[str(p.id)].languages == ["hu", "ro"]
    assert "excerpt" not in valid.model_dump()["references"][0]
    assert p.text == "Magyar és română: az eredeti feltétel 2026."
    p.text += "altered"
    with pytest.raises(ValueError, match="integrity"):
        evidence.bind_extraction(extraction(p, [valid]), {str(p.id): p}, {"r"}, {"Scope A"})


def test_withheld_or_permission_held_passages_never_bind_support():
    p = passage()
    p.provenance["policy_scope_hold"] = {"reason": "Unreviewed rights"}
    accepted, _, errors, _ = evidence.bind_extraction(
        extraction(p, [choice(p)]), {str(p.id): p}, {"r"}, {"Scope A"}
    )
    assert not accepted and errors
    p.provenance.clear()
    p.text = None
    with pytest.raises(ValueError, match="integrity"):
        evidence.bind_extraction(extraction(p, [choice(p)]), {str(p.id): p}, {"r"}, {"Scope A"})


def answer_controller(monkeypatch, count=504):
    calls, checkpoints = [], []
    c = N(
        engine=N(),
        project_id=uuid.uuid4(),
        run_id=uuid.uuid4(),
        task_id=uuid.uuid4(),
        epoch=None,
        round=0,
        processed=set(),
        queries={},
        documents={},
        config=AcquisitionConfig(
            scope=AcquisitionScope(languages=["en"], jurisdictions=["Scope A"]),
            require_language_coverage=False,
            require_jurisdiction_coverage=False,
            require_disconfirmation=False,
        ),
        inputs={
            "brief": {"question": "Original technical requirements"},
            "source_policy": {
                "metadata_only_domains": ["navigation.example.org"],
                "usable_original_domains": ["original.example.org"],
            },
        },
        requirements={f"r{i}": f"Original technical question {i}" for i in range(4)},
        limit_gaps=[],
    )
    rows = []
    for n in range(count):
        links = [
            {
                "id": f"e{n}-{i}",
                "status": "verified",
                "stance": "supporting",
                "source_id": f"source-{i}",
                "source_url": f"https://original.example.org/{i}",
                "source_title": f"Recorded original {i}",
                "document_id": f"document-{i}",
                "passage_id": f"passage-{i}",
                "authority": "primary",
                "origin": "external",
                "independence_group": f"independent-{i}",
                "verification": {"verified": True},
                "quotation_allowed": False,
                "redistribution_allowed": False,
                "verification_target": "original_document_statement",
                "original": "Retained exact original",
                "excerpt": "Retained exact original",
            }
            for i in range(2)
        ]
        rows.append(
            {
                "id": str(n),
                "text": f"DETAILED-CORPUS-CLAIM-{n}",
                "kind": "direct",
                "status": "supported",
                "jurisdiction": "Scope A",
                "validated_applicability_ids": ["Scope A"],
                "time_period": "2026",
                "requirement_ids": list(c.requirements),
                "evidence": links,
            }
        )

    async def records(controller):
        return rows, []

    async def checkpoint(kind, value):
        checkpoints.append((kind, value))

    async def model(key, role, schema, context, *, validate):
        calls.append((key, role, schema, context))
        assert schema is QuestionAssessment
        value = QuestionAssessment(
            requirement_id=context["requirement_id"],
            state="partial",
            provisional_answer="SIMULATED provisional technical answer; scope remains unresolved.",
            supporting_evidence_ids=[
                e["id"]
                for r in context["support"]
                for e in r["evidence"]
                if e["stance"] == "supporting"
            ][:40],
            gaps=[
                QuestionGap(
                    key="remaining-scope",
                    text="Exact operating scope remains unresolved",
                    human_only=False,
                )
            ],
            followup_queries=[],
            additional_research_justified=False,
        )
        validate(value)
        return value

    c.checkpoint, c.model, c.validate_query = checkpoint, model, lambda q: None
    c.validate_source_scope = lambda: None
    monkeypatch.setattr(answers, "_records", records)
    return c, rows, calls, checkpoints


async def test_four_answers_are_bounded_permission_aware_and_report_has_no_corpus_appendix(
    monkeypatch,
):
    c, rows, calls, checkpoints = answer_controller(monkeypatch)
    coverage = await answers.assess_questions(c, ProjectResearchConfig())
    assert len(calls) == 4 and all(call[1] == "acquisition_coverage" for call in calls)
    assert all(len(json.dumps(call[3], ensure_ascii=False)) <= 25000 for call in calls)
    assert all(
        call[3]["source_policy"]["metadata_only_domains"] == ["navigation.example.org"]
        for call in calls
    )
    assert coverage["deferred_corpus"]["claim_count"] == 504
    manifests = [v for k, v in checkpoints if k == "question_evidence_selection_v2"]
    assert len(manifests) == 4 and all(v["deferred_claim_ids"] for v in manifests)
    report = await answers.render_answer_report(c, coverage)
    assert report.count("## Original technical question") == 4
    assert (
        "SIMULATED provisional technical answer" in report
        and "https://original.example.org/" in report
    )
    assert "DETAILED-CORPUS-CLAIM-" not in report and "Retained exact original" not in report
    assert "separate research export" in report and len(calls) == 4
    assert len(rows) == 504


async def test_resource_limited_reassessment_keeps_all_prior_answers(monkeypatch):
    c, rows, _, _ = answer_controller(monkeypatch, 2)
    original = await answers.assess_questions(c, ProjectResearchConfig())

    async def exhausted(*args, **kwargs):
        raise BudgetExhausted("SIMULATED stage ceiling")

    rows[0]["text"] += " materially revised coverage"
    c.model = exhausted
    later = await answers.assess_questions(c, ProjectResearchConfig())
    assert len(later["requirements"]) == 4 and not later["complete"]
    assert all(
        r["prior_answer_retained"] and r["reassessment_incomplete"] for r in later["requirements"]
    )
    assert [r["provisional_answer"] for r in later["requirements"]] == [
        r["provisional_answer"] for r in original["requirements"]
    ]


async def test_report_cannot_promote_unverified_support(monkeypatch):
    c, rows, _, _ = answer_controller(monkeypatch, 2)
    coverage = await answers.assess_questions(c, ProjectResearchConfig())
    for row in rows:
        for link in row["evidence"]:
            link["status"] = "unsupported"
    with pytest.raises(ValueError, match="unverified"):
        await answers.render_answer_report(c, coverage)


async def test_cached_search_purposes_credit_only_their_explicit_requirement_and_intent(
    monkeypatch,
):
    c, _, _, _ = answer_controller(monkeypatch, 2)
    c.config.require_disconfirmation = True
    original = SearchQuery(
        query="Recorded original technical scope",
        requirement_ids=["r0"],
        language="en",
        jurisdiction="Scope A",
        source_type="original",
        intent="original",
    )
    contrary_use = original.model_copy(update={"requirement_ids": ["r1"], "intent": "disconfirm"})
    c.queries = {"one-physical-request": original}
    c.search_uses = {"one-physical-request": [original, contrary_use]}
    coverage = await answers.assess_questions(c, ProjectResearchConfig())
    assert "r1: contrary evidence/alternative explanations not searched" not in coverage["gaps"]
    assert "r0: contrary evidence/alternative explanations not searched" in coverage["gaps"]
    assert "r2: contrary evidence/alternative explanations not searched" in coverage["gaps"]
    assert len(c.queries) == 1


@pytest.mark.integration
async def test_direct_claim_persistence_is_idempotent_and_retains_exact_provenance(
    database, project
):
    original = "Magyar feltétel; condiție română — 2026."
    async with database.transaction() as session:
        task = ResearchTask(
            project_id=project.id,
            text="Offline canonical persistence",
            canonical_key=digest("offline-task"),
        )
        source = Source(
            project_id=project.id,
            original_url="https://fixture.example.org/original",
            canonical_url="https://fixture.example.org/original",
            title="Authored offline fixture",
        )
        session.add_all([task, source])
        await session.flush()
        doc = AcquisitionDocument(
            project_id=project.id,
            source_id=source.id,
            raw_content_hash=digest(original),
            text_hash=digest(original),
            policy_hash=digest("authored-fixture"),
            byte_size=len(original.encode()),
            provenance={"origin": "external"},
        )
        session.add(doc)
        await session.flush()
        p = SourcePassage(
            project_id=project.id,
            source_id=source.id,
            acquisition_document_id=doc.id,
            content_hash=digest(original),
            text=original,
            locator="authored fixture",
            start_offset=0,
            end_offset=len(original),
        )
        session.add(p)
        await session.flush()
    c = N(
        engine=N(db=database),
        project_id=project.id,
        run_id=uuid.uuid4(),
        task_id=task.id,
        epoch=None,
        requirements={"r": "Recorded requirement"},
        processed=set(),
        config=AcquisitionConfig(scope=AcquisitionScope(jurisdictions=["Scope A"])),
    )
    value = extraction(p, [choice(p)])
    await evidence._persist_choices(c, value, {str(p.id): p}, complete_ids=set())
    assert not c.processed
    await evidence._persist_choices(c, value, {str(p.id): p})
    async with database.transaction() as session:
        link = await session.scalar(select(Evidence).where(Evidence.project_id == project.id))
        link.verification_status = "verified"
        link.provenance = {**link.provenance, "verification_processing": "completed"}
    await evidence._persist_choices(c, value, {str(p.id): p})
    async with database.transaction() as session:
        claims = list(await session.scalars(select(Claim).where(Claim.project_id == project.id)))
        links = list(
            await session.scalars(select(Evidence).where(Evidence.project_id == project.id))
        )
        findings = list(
            await session.scalars(select(Finding).where(Finding.project_id == project.id))
        )
        persisted = await session.get(SourcePassage, p.id)
    assert len(claims) == len(links) == len(findings) == 1
    assert c.processed == {str(p.id)} and links[0].excerpt == original
    assert links[0].source_id == source.id and links[0].passage_id == p.id
    assert links[0].provenance["source_content_hash"] == digest(original)
    assert links[0].provenance["passage_content_hash"] == p.content_hash
    assert (
        links[0].verification_status == "verified"
        and links[0].provenance["verification_processing"] == "completed"
    )
    assert claims[0].provenance["reference_binding"] == "retained-passage"
    assert (
        persisted.provenance["processing_v2_by_scope"][evidence._scope(c)]["status"] == "complete"
    )
