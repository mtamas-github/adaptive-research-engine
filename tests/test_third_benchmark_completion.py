"""Recorded third benchmark, private in-memory replay; no provider or database writes.

Recorded provider outputs retain their genuine factual content. The one explicitly
labelled counterfactual changes only classification metadata to exercise the new
limitations contract; it is never written as research evidence.
"""

from __future__ import annotations

import copy
import hashlib
import json
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace as N

import pytest

from research_engine.acquisition_config import AcquisitionScope
from research_engine.agents.acquisition import FetchReceipt
from research_engine.agents.answers import QuestionAssessment
from research_engine.config import Configuration
from research_engine.project_config import ProjectResearchConfig
from research_engine.services import acquisition, answers, evidence
from research_engine.services.acquisition import EvidenceAcquisition
from research_engine.services.acquisition_store import digest

FIXTURES = Path(__file__).parent / "fixtures" / "third-benchmark-completion"
RUN_ID = uuid.UUID("55adf9f0-fdfd-4e1b-a6e7-976fb9e76698")
TASK_ID = uuid.UUID("5cc13c65-5a67-43a3-a37c-d4b331dff03c")
PROJECT_ID = uuid.UUID("b037492c-3a42-41c3-8348-088efd59b78c")
PRODUCTION_RECORDS = answers._records


def saved(name):
    return json.loads((FIXTURES / name).read_text())


def row_object(row):
    return N(
        **{
            key: uuid.UUID(value) if value and (key == "id" or key.endswith("_id")) else value
            for key, value in copy.deepcopy(row).items()
        }
    )


async def recorded_first_frontier(*, include_later_claims=False):
    """Project actual first seven claims/verdicts, preserving all original IDs/text."""
    corpus = saved("source-documents.json")
    first = saved("first-coverage.json")
    before_first_assessment = "2026-12-03 09:09:15"
    if not include_later_claims:
        corpus["claims"] = [
            row for row in corpus["claims"] if row["created_at"] < before_first_assessment
        ]
    claim_ids = {row["id"] for row in corpus["claims"]}
    corpus["evidence"] = [row for row in corpus["evidence"] if row["claim_id"] in claim_ids]
    assert len(corpus["claims"]) == len(corpus["evidence"]) == (13 if include_later_claims else 7)
    objects = {kind: [row_object(row) for row in rows] for kind, rows in corpus.items()}

    # Progress is replayed from exact saved first-frontier outcomes rather than
    # using the final database state, in which all four passages were complete.
    outcomes = {}
    for name in ("extraction-1-response-1.json", "extraction-2-response-1.json"):
        outcomes.update({p["passage_id"]: p for p in saved(name)["passages"]})
    scope = f"{RUN_ID}:{TASK_ID}:base"
    for p in objects["passages"]:
        outcome = outcomes[str(p.id)]
        assessment = {k: outcome[k] for k in ("passage_id", "material", "languages", "rationale")}
        progress = {"status": outcome["status"], "assessment": assessment}
        p.provenance["processing_v2_by_scope"] = {scope: progress}
        p.provenance["processing_assessment"] = assessment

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

    config = Configuration.model_validate(saved("recorded-config.json"))
    c = EvidenceAcquisition(
        N(config=config, db=N(transaction=transaction)), PROJECT_ID, RUN_ID, TASK_ID
    )
    c.inputs = copy.deepcopy(saved("snapshot.json")["payload"])
    pc = ProjectResearchConfig.model_validate(c.inputs["project_config"])
    c.config.scope = AcquisitionScope.model_validate(c.inputs["scope"])
    c.config.permissions = pc.acquisition_permissions
    brief = c.inputs["brief"]
    c.requirements = {f"req-{i + 1}": text for i, text in enumerate(brief["evidence_requirements"])}
    c.requirements["completion"] = brief["completion_criteria"]
    c.documents = {
        digest(source["canonical_url"]): FetchReceipt.model_validate(receipt)
        for source in corpus["sources"]
        for receipt in saved("fetch-receipts.json")
        if source["id"] == receipt["source_id"]
    }
    c.processed = {
        str(p.id) for p in objects["passages"] if outcomes[str(p.id)]["status"] == "complete"
    }
    assert len(c.processed) == 1
    assert set(first["deferred_corpus"]["pending_passage_ids"]) == {
        str(p.id) for p in objects["passages"] if str(p.id) not in c.processed
    }
    rows, passages = await PRODUCTION_RECORDS(c)
    c.engine.db = None
    return c, pc, rows, passages


def replay_coverage(monkeypatch, c, rows, passages, *, metadata_only_counterfactual=False):
    calls, checkpoints = [], []

    async def records(controller):
        return rows, passages

    async def checkpoint(kind, payload):
        checkpoints.append((kind, copy.deepcopy(payload)))

    async def model(key, role, schema, context, *, validate):
        assert role == "acquisition_coverage"
        profile = c.engine.config.models[c.config.coverage_profile]
        assert len(json.dumps(context, ensure_ascii=False)) <= profile.max_context_chars - 500
        calls.append(copy.deepcopy(context))
        requirement_id = context["requirement_id"]
        if requirement_id == "req-1":
            raw = saved("coverage-req-1-response-1.json")
        elif metadata_only_counterfactual:
            raw = saved("coverage-req-2-response-1.json")
            # Explicit simulation of the new response contract, not a mutation or
            # reinterpretation of the historical model response in production.
            for gap in raw["gaps"]:
                gap["material"] = False
        else:
            raw = saved("coverage-req-2-response-3.json")
        value = schema.model_validate(raw)
        validate(value)
        return value

    monkeypatch.setattr(answers, "_records", records)
    c.checkpoint, c.model = checkpoint, model
    return calls, checkpoints


def test_original_recorded_artifacts_have_not_been_changed():
    manifest = saved("manifest.json")
    for name, ref in manifest["files"].items():
        assert hashlib.sha256((FIXTURES / name).read_bytes()).hexdigest() == ref["sha256"]
    original = saved("coverage-req-2-response-1.json")
    assert original["state"] == "supported" and original["gaps"]
    assert all("material" not in gap for gap in original["gaps"])


@pytest.mark.parametrize("metadata_only_counterfactual", [False, True])
async def test_recorded_first_answers_preserve_strict_outstanding_search_obligations(
    monkeypatch, metadata_only_counterfactual
):
    c, pc, rows, passages = await recorded_first_frontier()
    before = copy.deepcopy(saved("source-documents.json"))
    calls, _ = replay_coverage(
        monkeypatch,
        c,
        rows,
        passages,
        metadata_only_counterfactual=metadata_only_counterfactual,
    )
    coverage = await answers.assess_questions(c, pc)
    assert [ctx["requirement_id"] for ctx in calls] == ["req-1", "req-2"]
    assert coverage["criteria_satisfied"] is True
    assert all(item["satisfied"] for item in coverage["requirements"])
    assert coverage["complete"] is False
    assert len(coverage["deferred_corpus"]["pending_passage_ids"]) == 3
    assert not any("language" in gap.casefold() for gap in coverage["gaps"])
    outstanding = [o for o in coverage["methodology_obligations"] if not o["satisfied"]]
    assert outstanding and all("disconfirm" in o["kind"] for o in outstanding)
    assert not coverage["followup_queries"]
    assert not c.queries and not c.search_uses
    if metadata_only_counterfactual:
        relationship = next(r for r in coverage["requirements"] if r["requirement_id"] == "req-2")
        assert relationship["limitations"]
        assert not any(g.get("material", True) for g in relationship["gaps"])
    assert saved("source-documents.json") == before


async def test_actual_controller_reports_at_first_supported_frontier_without_more_processing(
    monkeypatch,
):
    c, pc, rows, passages = await recorded_first_frontier()
    calls, checkpoints = replay_coverage(monkeypatch, c, rows, passages)
    coverage = await answers.assess_questions(c, pc)
    state = saved("first-question-state.json")
    state["coverage"] = copy.deepcopy(coverage)
    assert state["pending_processing"]
    prior_pending = copy.deepcopy(state["pending_processing"])

    async def unchanged(*args, **kwargs):
        return None

    async def question_state(controller):
        return copy.deepcopy(state)

    async def approved_leads(controller):
        return []

    async def no_more_processing(*args, **kwargs):
        pytest.fail(
            "Supported original criteria must not trigger another extraction, search or verification sweep"
        )

    async def no_more_assessment(key, role, schema, context, **kwargs):
        if role == "acquisition_writer":
            # Factual synthesis is a distinct deliverable step, not another
            # assessment or research sweep. Its resource fallback keeps facts.
            from research_engine.services.budgets import BudgetExhausted

            raise BudgetExhausted("OFFLINE writer allowance exhausted")
        pytest.fail("Supported unchanged criteria must not be reassessed")

    monkeypatch.setattr(c, "load_inputs", unchanged)
    monkeypatch.setattr(c, "restore", unchanged)
    monkeypatch.setattr(evidence, "restore_processing", unchanged)
    monkeypatch.setattr(acquisition, "load_question_state", question_state)
    monkeypatch.setattr(acquisition, "_approved_leads", approved_leads)
    monkeypatch.setattr(acquisition.evidence, "extract", no_more_processing)
    monkeypatch.setattr(acquisition.evidence, "verify", no_more_processing)
    monkeypatch.setattr(c, "search", no_more_processing)
    monkeypatch.setattr(c, "acquire", no_more_processing)
    monkeypatch.setattr(c, "model", no_more_assessment)
    outcome = await c.run({}, [], pc)
    assert not outcome.technical_failure
    assert not outcome.complete
    assert outcome.coverage["criteria_satisfied"]
    assert outcome.coverage["stop_reason"] == "methodology_obligations_unmet"
    assert all(item["satisfied"] for item in outcome.coverage["requirements"])
    assert outcome.coverage["processing"]["pending_available_passages"] == 3
    assert len(calls) == 2
    last_state = next(
        payload for kind, payload in reversed(checkpoints) if kind == "acquisition_question_state"
    )
    assert last_state["pending_processing"] == prior_pending
    assert c.processed == {"4c28834d-3d68-4d1d-98b4-bcfda0c8d109"}
    assert "Tidal currents" in outcome.result.report or "tidal currents" in outcome.result.report
    assert "[E:" in outcome.result.report


async def test_later_overlapping_verified_records_do_not_repeat_supported_answers(monkeypatch):
    c, pc, rows, passages = await recorded_first_frontier()
    calls, _ = replay_coverage(monkeypatch, c, rows, passages)
    original = await answers.assess_questions(c, pc)
    assert original["criteria_satisfied"] and len(calls) == 2

    # Replay the six actual later claims/verdicts and their changed passage
    # completion states. They revisit the same retained originals, without
    # invalidating support or presenting opposing evidence.
    later, _, later_rows, _ = await recorded_first_frontier(include_later_claims=True)
    rows[:] = later_rows
    c.processed.update(str(p.id) for p in passages)
    c.acquired_documents = later.acquired_documents
    for document in c.acquired_documents:
        for passage in document["retained_passages"]:
            passage["processed"] = True
    assert len(rows) == 13
    repeated = await answers.assess_questions(c, pc)
    assert len(calls) == 2
    assert repeated["criteria_satisfied"]
    assert all(item["satisfied"] for item in repeated["requirements"])
    assert not repeated.get("reassessment_incomplete")


@pytest.mark.parametrize(
    "change", ["invalidated_support", "verified_opposition", "changed_cited_text", "material_lead"]
)
async def test_relevant_invalidated_or_conflicting_support_reopens_affected_criteria(
    monkeypatch, change
):
    c, pc, rows, passages = await recorded_first_frontier()
    calls, _ = replay_coverage(monkeypatch, c, rows, passages)
    await answers.assess_questions(c, pc)
    assert len(calls) == 2
    target = next(e for row in rows for e in row["evidence"] if e["id"].startswith("8a379ac3"))
    leads = []
    if change == "invalidated_support":
        target["status"] = "unsupported"
    elif change == "changed_cited_text":
        target["original"] += " SIMULATED material change to a cited original version."
    elif change == "material_lead":
        leads = [
            {
                "key": "SIMULATED-material-challenge",
                "requirement_id": "req-1",
                "text": "SIMULATED evidence challenges the accepted distinction.",
                "material": True,
            }
        ]
    else:
        # SIMULATED classification change solely to verify the guard. No real
        # NOAA finding/verdict is changed, persisted or presented as contradictory.
        opposing = copy.deepcopy(target)
        opposing["id"] = "SIMULATED-opposing-evidence"
        opposing["stance"] = "opposing"
        next(row for row in rows if target in row["evidence"])["evidence"].append(opposing)

    second_calls = []

    async def reassess(key, role, schema, context, *, validate):
        second_calls.append(context["requirement_id"])
        value = QuestionAssessment(
            requirement_id=context["requirement_id"],
            state="partial",
            provisional_answer="SIMULATED reassessment: material conflicting or invalidated support requires review.",
            supporting_evidence_ids=[],
            gaps=[
                {
                    "key": "changed-support",
                    "text": "SIMULATED material unresolved support",
                    "human_only": False,
                }
            ],
            followup_queries=[],
            additional_research_justified=False,
        )
        validate(value)
        return value

    c.model = reassess
    changed = await answers.assess_questions(c, pc, gap_leads=leads)
    assert "req-1" in second_calls
    assert "req-2" not in second_calls
    assert not changed["criteria_satisfied"]
    assert not next(r for r in changed["requirements"] if r["requirement_id"] == "req-1")[
        "satisfied"
    ]


async def test_nonmaterial_or_unrelated_new_leads_do_not_repeat_supported_assessments(monkeypatch):
    c, pc, rows, passages = await recorded_first_frontier()
    calls, _ = replay_coverage(monkeypatch, c, rows, passages)
    await answers.assess_questions(c, pc)
    leads = [
        {
            "key": "SIMULATED-qualification",
            "requirement_id": "req-1",
            "text": "SIMULATED ordinary limitation",
            "material": False,
        },
        {
            "key": "SIMULATED-unrelated",
            "requirement_id": "unrelated",
            "text": "SIMULATED unrelated material lead",
            "material": True,
        },
    ]
    reused = await answers.assess_questions(c, pc, gap_leads=leads)
    assert len(calls) == 2
    assert reused["criteria_satisfied"]
