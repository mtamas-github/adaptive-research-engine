"""Bounded factual synthesis controls with explicitly fictional source records."""

from __future__ import annotations

import copy
import json
import uuid
from types import SimpleNamespace as N
from typing import Any

import pytest

from research_engine.agents.answers import (
    FactualStatement,
    FactualSubject,
    FactualSynthesisBatch,
    ResearchNarrative,
    SynthesisDisposition,
)
from research_engine.services import answers
from research_engine.services.budgets import BudgetExhausted


def _fallback_synthesis(records: list[dict[str, Any]], reason: str) -> FactualSynthesisBatch:
    return FactualSynthesisBatch(
        sections=[
            FactualSubject(
                title="Retained findings pending narrative consolidation",
                requirement_ids=sorted({i for row in records for i in row["requirement_ids"]}),
                statements=[
                    FactualStatement(
                        text=row["text"],
                        claim_ids=[row["id"]],
                        evidence_ids=[e["id"] for e in row["evidence"]],
                        classification=row["classification"],
                        qualifications=[
                            "Narrative consolidation incomplete; original finding and source qualifications preserved."
                        ],
                    )
                    for row in records
                ],
            )
        ]
        if records
        else [],
        dispositions=[
            SynthesisDisposition(claim_id=row["id"], status="included", reason=reason)
            for row in records
        ],
    )


def synthesis_controller(monkeypatch, count=3, cap=40000):
    c = N(
        engine=N(
            config=N(
                agents={"acquisition_writer": "writer"},
                models={"writer": N(max_context_chars=cap, max_output_tokens=8192)},
            )
        ),
        project_id=uuid.uuid4(),
        run_id=uuid.uuid4(),
        task_id=uuid.uuid4(),
        inputs={"brief": {"question": "What does the fictional instrument record?"}},
        requirements={"r": "Describe the fictional observation and its limitations"},
    )
    rows = [
        {
            "id": f"c{i}",
            "text": f"OFFLINE FICTIONAL observation {i}; version 2024.",
            "kind": "direct",
            "status": "supported",
            "material": True,
            "requirement_ids": ["r"],
            "time_period": "2024",
            "evidence": [
                {
                    "id": f"e{i}",
                    "status": "verified",
                    "stance": "supporting",
                    "source_id": "s",
                    "document_id": "d",
                    "passage_id": f"p{i}",
                    "source_url": "https://fictional.example/owned",
                    "source_title": "Authored fictional original",
                    "origin": "external",
                    "verification": {"verified": True},
                    "verification_processing": "completed",
                    "processing_allowed": True,
                }
            ],
        }
        for i in range(count)
    ]
    checkpoints, calls = [], []

    async def records(controller):
        return rows, []

    async def checkpoint(kind, value):
        checkpoints.append((kind, copy.deepcopy(value)))

    async def model(key, role, schema, context):
        calls.append((key, role, context))
        assert schema is ResearchNarrative and role == "acquisition_writer"
        value = _fallback_synthesis(context["claims"], "OFFLINE simulated writer output")
        return schema.model_validate(
            value.model_dump(
                include={"sections"},
                exclude={"sections": {"__all__": {"statements": {"__all__": {"claim_ids"}}}}},
            )
        )

    c.checkpoint, c.model = checkpoint, model
    monkeypatch.setattr(answers, "_records", records)
    return c, rows, calls, checkpoints


async def test_compact_projection_never_leaks_originals_rationales_or_held_claims(monkeypatch):
    c, rows, _, _ = synthesis_controller(monkeypatch)
    rows[0]["evidence"][0].update(
        original="DO NOT SEND ORIGINAL",
        excerpt="DO NOT SEND EXCERPT",
        verification={"verified": True, "passes": [{"rationale": "DO NOT SEND RATIONALE"}]},
    )
    rows[1]["evidence"][0].update(permission_scope_hold={"reason": "Not permitted"})
    rows[1]["text"] = "DO NOT SEND HELD CLAIM"
    rows[2]["evidence"][0].update(status="unsupported", verification={"verified": False})
    rows[2]["text"] = "DO NOT SEND REJECTED CLAIM"
    before = copy.deepcopy(rows)
    prepared = await answers.prepare_synthesis(c, {"complete": False})
    packed = json.dumps(prepared["contexts"])
    assert "DO NOT SEND" not in packed
    assert [r["id"] for r in prepared["records"]] == ["c0"]
    assert len(prepared["sources"]) == 1 and len(prepared["inventory"]) == 3
    assert rows == before


async def test_large_corpus_stage_limit_preserves_all_material_without_oversized_context(
    monkeypatch,
):
    c, rows, calls, _ = synthesis_controller(monkeypatch, count=250, cap=12000)
    prepared = await answers.prepare_synthesis(c, {"complete": False})
    assert len(prepared["contexts"]) > 1
    assert all(size <= 9500 for size in prepared["context_chars"])
    working = c.model

    async def limited(*args, **kwargs):
        if calls:
            raise BudgetExhausted("OFFLINE report call ceiling exhausted")
        return await working(*args, **kwargs)

    c.model = limited
    payload = await answers.synthesize_research(c, {"complete": False}, prepared=prepared)
    assert payload["synthesis_status"] == "partial_consolidation"
    assert len(payload["dispositions"]) == len(rows) == 250
    assert {r["id"] for r in payload["unrepresented_findings"]} == {
        r["claim_id"] for r in payload["dispositions"] if r["status"] == "deferred"
    }
    assert "Material outside" in payload["report"]
    assert payload["unrepresented_findings"]
    assert len(calls) == 1


async def test_inference_has_verified_premises_and_never_changes_evidence_status(monkeypatch):
    c, rows, _, _ = synthesis_controller(monkeypatch, count=1)
    prepared = await answers.prepare_synthesis(c, {"complete": False})
    value = _fallback_synthesis(prepared["records"], "OFFLINE")
    statement = value.sections[0].statements[0]
    statement.classification = "supported_inference"
    statement.text = "OFFLINE inference: the observation is specific to its stated source vintage."
    statement.qualifications = [
        "An inference from the cited source-bound premise, not independent evidence."
    ]
    answers.validate_synthesis_batch(value, prepared["contexts"][0])
    bad = value.model_copy(deep=True)
    bad.sections[0].statements[0].evidence_ids = ["foreign"]
    with pytest.raises(ValueError, match="outside its premises"):
        answers.validate_synthesis_batch(bad, prepared["contexts"][0])
    assert rows[0]["evidence"][0]["status"] == "verified"


async def test_provisional_and_verified_conflicts_cannot_be_promoted_or_hidden(monkeypatch):
    c, rows, _, _ = synthesis_controller(monkeypatch, count=2)
    rows[0]["status"] = "provisional"
    rows[0]["evidence"][0].update(
        status="unsupported", verification={}, verification_processing="unprocessed"
    )
    opposing = copy.deepcopy(rows[1]["evidence"][0])
    opposing.update(id="opposing", stance="opposing")
    rows[1]["evidence"].append(opposing)
    rows[1]["status"] = "disputed"
    prepared = await answers.prepare_synthesis(c, {"complete": False})
    value = _fallback_synthesis(prepared["records"], "OFFLINE")
    answers.validate_synthesis_batch(value, prepared["contexts"][0])
    assert value.sections[0].statements[0].classification == "provisional"
    assert value.sections[0].statements[1].classification == "contradictory"
    bad = value.model_copy(deep=True)
    bad.sections[0].statements[0].classification = "verified_fact"
    with pytest.raises(ValueError, match="cannot become verified"):
        answers.validate_synthesis_batch(bad, prepared["contexts"][0])
    bad = value.model_copy(deep=True)
    bad.sections[0].statements[1].evidence_ids = ["e1"]
    with pytest.raises(ValueError, match="opposing original"):
        answers.validate_synthesis_batch(bad, prepared["contexts"][0])


async def test_deferred_material_remains_in_report_and_synthesis_does_not_complete_research(
    monkeypatch,
):
    c, rows, _, _ = synthesis_controller(monkeypatch, count=1)
    prepared = await answers.prepare_synthesis(c, {"complete": False})

    async def deferred(key, role, schema, context):
        return schema(sections=[])

    c.model = deferred
    coverage = {"complete": False, "stop_reason": "material_questions_unresolved"}
    payload = await answers.synthesize_research(c, coverage, prepared=prepared)
    assert rows[0]["text"] in payload["report"]
    assert "partial; unresolved criteria remain" in payload["report"]
    assert not coverage["complete"] and payload["synthesis_status"] == "partial_consolidation"


async def test_revalidating_saved_synthesis_rejects_later_invalidated_support(monkeypatch):
    c, rows, _, _ = synthesis_controller(monkeypatch, count=1)
    payload = await answers.synthesize_research(c, {"complete": True})
    rows[0]["evidence"][0].update(status="unsupported", verification={"verified": False})
    with pytest.raises(ValueError, match="disposition|unknown"):
        answers.render_factual_synthesis(c, {"complete": True}, payload, rows)


async def test_writer_profile_changes_operation_identity_without_changing_knowledge(monkeypatch):
    c, _, _, _ = synthesis_controller(monkeypatch)
    before = await answers.prepare_synthesis(c, {"complete": False})
    c.engine.config.models["writer"].max_output_tokens = 4096
    after = await answers.prepare_synthesis(c, {"complete": False})
    assert before["fingerprint"] != after["fingerprint"]
    assert before["knowledge_fingerprint"] == after["knowledge_fingerprint"]


async def test_export_detects_changed_premises_instead_of_reusing_stale_narrative(monkeypatch):
    c, rows, _, _ = synthesis_controller(monkeypatch, count=1)
    coverage = {"complete": False}
    await answers.synthesize_research(c, coverage)
    rows[0]["text"] = "OFFLINE changed finding with the same persistent identifier"
    with pytest.raises(ValueError, match="no longer matches"):
        await answers.render_answer_report(c, coverage)


async def test_duplicate_disposition_preserves_history_without_duplicate_citations(monkeypatch):
    c, rows, _, _ = synthesis_controller(monkeypatch, count=2)
    prepared = await answers.prepare_synthesis(c, {"complete": False})
    representative = prepared["records"][0]
    duplicate = prepared["records"][1]
    value = _fallback_synthesis([representative], "OFFLINE equivalent finding")
    value.dispositions.append(
        SynthesisDisposition.model_validate(
            {
                "claim_id": duplicate["id"],
                "status": "merged",
                "reason": "OFFLINE duplicated observation from the same source and vintage",
                "represented_by_claim_ids": [representative["id"]],
            }
        )
    )
    value = FactualSynthesisBatch.model_validate(value.model_dump())
    answers.validate_synthesis_batch(value, prepared["contexts"][0])
    assert value.sections[0].statements[0].evidence_ids == [representative["evidence"][0]["id"]]
    bad = value.model_copy(deep=True)
    bad.dispositions[-1].represented_by_claim_ids = [duplicate["id"]]
    with pytest.raises(ValueError, match="self-referential"):
        answers.validate_synthesis_batch(bad, prepared["contexts"][0])
    assert all(e["status"] == "verified" for row in rows for e in row["evidence"])


async def test_cross_batch_premises_must_be_verified_and_shown(monkeypatch):
    c, rows, _, _ = synthesis_controller(monkeypatch, count=50, cap=13000)
    prepared = await answers.prepare_synthesis(c, {"complete": False})
    context = next(x for x in prepared["contexts"] if x.get("other_verified_findings"))
    local = context["claims"][0]["evidence"][0]["id"]
    other = context["other_verified_findings"][0]["evidence_ids"][0]

    def narrative(identifier):
        return ResearchNarrative.model_validate(
            {
                "sections": [
                    {
                        "title": "Fictional comparison",
                        "requirement_ids": ["r"],
                        "statements": [
                            {
                                "text": "These fictional records describe the same instrument.",
                                "classification": "supported_inference",
                                "qualifications": ["Only these two vintages were compared."],
                                "evidence_ids": [local, identifier],
                            }
                        ],
                    }
                ]
            }
        )

    valid, rejected = answers.bind_narrative(narrative(other), context, prepared["records"])
    assert not rejected and len(valid[0].statements[0].claim_ids) == 2
    _, rejected = answers.bind_narrative(
        narrative("unavailable-link"), context, prepared["records"]
    )
    assert rejected
