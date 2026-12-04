"""Offline replay of the saved benchmark's evidence and completion defects.

Recorded outcomes remain unchanged. Simulated assessments exercise orchestration,
not the factual truth or adequacy of any agricultural/scientific finding.
"""

from __future__ import annotations

import copy
import json
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace as N

import pytest

from research_engine.acquisition_config import AcquisitionConfig, AcquisitionScope
from research_engine.agents.answers import QuestionAssessment, QuestionGap
from research_engine.project_config import ProjectResearchConfig
from research_engine.services import answers, evidence

FIXTURES = Path(__file__).parent / "fixtures" / "fresh-benchmark-semantics"


def saved(name):
    return json.loads((FIXTURES / name).read_text())


def row_object(row):
    return N(
        **{
            key: uuid.UUID(value) if value and (key == "id" or key.endswith("_id")) else value
            for key, value in copy.deepcopy(row).items()
        }
    )


def recorded_controller():
    corpus = saved("source-documents.json")
    objects = {kind: [row_object(row) for row in rows] for kind, rows in corpus.items()}
    request = saved("coverage-req-1-last-request.json")["context"]
    brief = request["trusted_brief"]
    requirements = {f"req-{i + 1}": text for i, text in enumerate(brief["evidence_requirements"])}
    requirements["completion"] = brief["completion_criteria"]
    batches = iter(
        [
            objects["claims"],
            objects["evidence"],
            objects["sources"],
            objects["passages"],
            objects["documents"],
            objects["sources"],
        ]
    )

    class Session:
        async def scalars(self, statement):
            return next(batches)

    @asynccontextmanager
    async def transaction():
        yield Session()

    profile = N(max_context_chars=28000)
    c = N(
        project_id=uuid.UUID("89813020-d83d-4670-9185-6dced4bbe1fc"),
        run_id=uuid.UUID("ca74e58d-21f1-4e3d-9ee0-ac4d947bc656"),
        task_id=uuid.UUID("861c6545-142d-490b-a8c4-9dd8b555c6a2"),
        engine=N(
            db=N(transaction=transaction),
            config=N(
                models={"luna_low": profile, "verifier": profile},
                agents={"verifier": "verifier"},
                workflow=N(verification_passes=1),
            ),
        ),
        config=AcquisitionConfig(
            scope=AcquisitionScope.model_validate(request["scope"]),
            coverage_profile="luna_low",
            require_language_coverage=False,
            require_jurisdiction_coverage=False,
            require_disconfirmation=False,
        ),
        inputs={"brief": brief, "source_policy": request["source_policy"]},
        requirements=requirements,
        processed={str(p.id) for p in objects["passages"]},
        documents={
            item["receipt"]["document_id"]: N(**item["receipt"])
            for item in saved("retrieval-receipts.json")
        },
        queries={},
        limit_gaps=[],
        round=0,
    )
    c.validate_source_scope = lambda: None
    c.validate_query = lambda q: None
    return c, objects


async def test_saved_seven_verified_records_survive_real_projection_and_combined_selection():
    c, objects = recorded_controller()
    before = copy.deepcopy(saved("source-documents.json"))
    rows, passages = await answers._records(c)
    context, manifest, eligible = answers._selection(
        c, "completion", c.requirements["completion"], rows, []
    )
    assert answers.completion_components(c) == ["req-1", "req-2"]
    assert len(eligible) == 7
    assert len(manifest["selected_support_evidence_ids"]) == 7
    assert len(context["acquired_documents"]) == 2
    assert len(json.dumps(context, ensure_ascii=False)) < 28000
    assert context["verification_standard"]["independent_url_download_required"] is False
    assert {e["status"] for row in rows for e in row["evidence"]} == {"verified", "unsupported"}
    assert len([e for row in rows for e in row["evidence"] if e["status"] == "unsupported"]) == 4
    for original in context["originals"].values():
        assert original["text"]
    bound = next(iter(context["support"]))["evidence"][0]
    assert bound["status"] == "verified" and bound["id"] in eligible
    assert eligible[bound["id"]]["verification"]["passes"][0]["rationale"]
    assert all(r["retrieval_status"] == "retrieved" for r in c.acquired_documents)
    assert all(not r["full_document_retained"] for r in c.acquired_documents)
    assert len(passages) == 4
    assert saved("source-documents.json") == before
    assert len([e for e in objects["evidence"] if e.verification_status == "verified"]) == 7


async def test_literal_completion_reuses_current_components_and_genuine_gaps(monkeypatch):
    c, _ = recorded_controller()
    rows, passages = await answers._records(c)
    c.engine.db = None
    calls, checkpoints = [], []

    async def records(controller):
        return rows, passages

    async def checkpoint(kind, value):
        checkpoints.append((kind, value))

    async def model(key, role, schema, context, *, validate):
        calls.append(context)
        value = QuestionAssessment(
            requirement_id=context["requirement_id"],
            state="supported" if context["requirement_id"] == "req-1" else "partial",
            provisional_answer="SIMULATED assessment used solely to test component aggregation.",
            supporting_evidence_ids=[
                link["id"]
                for row in context["support"]
                for link in row["evidence"]
                if link["stance"] == "supporting"
            ],
            gaps=[]
            if context["requirement_id"] == "req-1"
            else [
                QuestionGap(
                    key="genuine-qualification",
                    text="SIMULATED unresolved qualification",
                    human_only=False,
                )
            ],
            followup_queries=[],
            additional_research_justified=False,
        )
        validate(value)
        return value

    monkeypatch.setattr(answers, "_records", records)
    c.checkpoint, c.model = checkpoint, model
    coverage = await answers.assess_questions(
        c, ProjectResearchConfig.model_validate({"evidence_policy": {"min_independent_sources": 1}})
    )
    assert [ctx["requirement_id"] for ctx in calls] == ["req-1", "req-2"]
    # Derived completion needs no slot; closing repairs protect only later criteria.
    assert [ctx["_coverage_required_calls"] for ctx in calls] == [1, 0]
    component_ids = {
        eid for item in coverage["requirements"][:-1] for eid in item["supporting_evidence_ids"]
    }
    completion = coverage["requirements"][-1]
    assert set(completion["supporting_evidence_ids"]) == component_ids
    assert completion["state"] == "partial" and not completion["satisfied"]
    assert not coverage["complete"]
    assert "req-2" in completion["gaps"][0]["text"]
    assert completion["assessment_status"] == "derived_component_assessments"
    assert not completion["human_investigation_required"]
    assert len([kind for kind, _ in checkpoints if kind == "question_evidence_selection_v2"]) == 2


def test_distinct_completion_remains_separate_and_single_duplicate_is_derived():
    c, _ = recorded_controller()
    c.requirements["completion"] += " An additional independently researched condition."
    assert answers.completion_components(c) == []
    assert answers.combined_completion(c, []) is None
    c.requirements = {"req-1": " A factual requirement. ", "completion": "A factual   requirement."}
    assert answers.completion_components(c) == ["req-1"]
    complete = answers.combined_completion(
        c,
        [
            {
                "requirement_id": "req-1",
                "satisfied": True,
                "state": "supported",
                "supporting_evidence_ids": ["existing-evidence"],
            }
        ],
    )
    assert complete["satisfied"] is True
    assert complete["supporting_evidence_ids"] == ["existing-evidence"]


async def test_actual_verification_request_includes_retained_adjacent_authorship_context():
    c, objects = recorded_controller()
    request = saved("verifier-1-request.json")["context"]
    requested = {item["evidence_id"] for item in request["evidence"]}
    group = [row for row in objects["evidence"] if str(row.id) in requested]
    captured = []

    class CapturedBeforeDispatch(Exception):
        pass

    async def model(key, role, schema, context, *, validate):
        captured.append(context)
        raise CapturedBeforeDispatch

    c.model = model
    with pytest.raises(CapturedBeforeDispatch):
        await evidence._verify_group(
            c,
            group,
            {r.id: r for r in objects["claims"]},
            {r.id: r for r in objects["passages"]},
            {r.id: r for r in objects["documents"]},
            {r.id: r for r in objects["sources"]},
        )
    context = captured[0]
    assert (
        "not a requirement to perform another HTTP download" in context["verification_instruction"]
    )
    footer_id = "cef327ef-fdf6-456f-b21e-1e2c0de1e7fc"
    assert "Author: NOAA" in context["adjacent_passages"][footer_id]["text"]
    assert context["adjacent_passages"][footer_id]["context_only"] is True
    assert footer_id not in context["passages"]
    assert len(json.dumps(context, ensure_ascii=False)) < 28000
    assert {e["evidence_id"] for e in context["evidence"]} == requested
    assert all(
        not d["retrieval_provenance"]["full_document_retained"]
        for d in context["documents"].values()
    )
    assert len([e for e in objects["evidence"] if e.verification_status == "unsupported"]) == 4


async def test_pending_extraction_receives_processed_neighbor_as_context_only(monkeypatch):
    c, objects = recorded_controller()
    primary_id = "61953f14-c27b-49d0-8bcc-919acc97d369"
    neighbor_id = "a1d5de7e-7d89-4164-bd16-011d748883fa"
    c.processed.remove(primary_id)
    before = set(c.processed)
    captured = []

    class CapturedBeforeDispatch(Exception):
        pass

    class Session:
        async def scalars(self, statement):
            return objects["documents"]

    @asynccontextmanager
    async def transaction():
        yield Session()

    async def load(controller):
        return objects["passages"], {row.id: row for row in objects["sources"]}

    async def model(key, role, schema, context, *, validate, repair_context=None):
        captured.append(context)
        raise CapturedBeforeDispatch

    c.engine.db = N(transaction=transaction)
    c.engine.config.agents["acquisition_extractor"] = "luna_low"
    c.model = model
    monkeypatch.setattr(evidence, "_load_passages", load)
    with pytest.raises(CapturedBeforeDispatch):
        await evidence.extract(c, max_batches=1, verification_max_groups=0)
    context = captured[0]
    assert [row["passage_id"] for row in context["passages"]] == [primary_id]
    assert context["adjacent_passages"][neighbor_id]["context_only"] is True
    assert (
        "referenceable_adjacent_passage_ids may support claims" in context["extraction_instruction"]
    )
    assert neighbor_id in context["referenceable_adjacent_passage_ids"]
    assert c.processed == before


def test_adjacent_context_never_exposes_held_text_or_marks_work_processed():
    c, objects = recorded_controller()
    primary, neighbour = objects["passages"][:2]
    assert primary.end_offset == neighbour.start_offset
    before = copy.deepcopy(primary.provenance)
    neighbour.provenance["policy_scope_hold"] = {"reason": "SIMULATED restriction"}
    context = {}
    evidence.add_adjacent_context(context, [primary], objects["passages"], 28000)
    assert str(neighbour.id) not in context["adjacent_passages"]
    neighbour.provenance.pop("policy_scope_hold")
    evidence.add_adjacent_context(context, [primary], objects["passages"], 600)
    assert not context["adjacent_passages"]
    assert context["adjacent_context_unavailable"]["passage_count"] == 1
    assert primary.provenance == before
    neighbour.text += "SIMULATED corruption"
    with pytest.raises(ValueError, match="integrity"):
        evidence.add_adjacent_context({}, [primary], objects["passages"], 28000)
