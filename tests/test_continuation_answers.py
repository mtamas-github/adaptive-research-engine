"""No-provider regressions for cited answers across linked research attempts."""

from __future__ import annotations

import copy

import pytest
from test_canonical_evidence_answers import answer_controller

from research_engine.agents.answers import QuestionAssessment
from research_engine.project_config import ProjectResearchConfig
from research_engine.providers.diagnostics import SemanticValidationError
from research_engine.services import answers
from research_engine.services.budgets import BudgetExhausted


async def test_partial_report_preserves_prior_citations_and_source_vintage(monkeypatch):
    c, rows, _, _ = answer_controller(monkeypatch, count=1)
    c.requirements = {"r0": "Original technical question"}
    rows[0]["requirement_ids"] = ["r0"]
    original = copy.deepcopy(rows)
    coverage = await answers.assess_questions(c, ProjectResearchConfig())
    item = coverage["requirements"][0]
    item["provisional_answer"] = "Earlier supported answer from the 2016 source version."
    item["limitations"] = ["The 2016 source has different weights from the 2024 version."]
    new = copy.deepcopy(rows[0])
    new.update(id="new", text="SIMULATED current-version independently verified finding")
    for n, link in enumerate(new["evidence"]):
        link["id"] = f"new-evidence-{n}"
    rows.append(new)
    rejected = copy.deepcopy(new)
    rejected.update(
        id="rejected", text="REJECTED compound weighting assertion", status="unsupported"
    )
    for n, link in enumerate(rejected["evidence"]):
        link.update(id=f"rejected-{n}", status="unsupported")
    rows.append(rejected)

    async def exhausted(*args, **kwargs):
        raise BudgetExhausted("SIMULATED stage allowance exhausted")

    c.model = exhausted
    coverage = await answers.assess_questions(c, ProjectResearchConfig())
    before = copy.deepcopy(rows)
    report = await answers.render_answer_report(c, coverage)
    assert "Earlier supported answer from the 2016 source version" in report
    assert "SIMULATED current-version independently verified finding" in report
    assert "2016 source has different weights from the 2024 version" in report
    assert "[E:e0-0]" in report and "[E:new-evidence-0]" in report
    assert "REJECTED compound" not in report and "[E:rejected-" not in report
    assert "not declared satisfied" in report and not coverage["complete"]
    assert rows == before and rows[:1] == original


async def test_coverage_correction_identifies_evidence_ids_not_passage_ids(monkeypatch):
    c, _, _, _ = answer_controller(monkeypatch, count=1)
    c.requirements = {"r0": "Original technical question"}

    async def wrong_reference(key, role, schema, context, *, validate):
        assert "never an original/passage/claim/source/document" in context["reference_contract"]
        value = QuestionAssessment(
            requirement_id="r0",
            state="partial",
            provisional_answer="SIMULATED response using the wrong identifier type",
            supporting_evidence_ids=["passage-0"],
            gaps=[],
            followup_queries=[],
            additional_research_justified=False,
        )
        with pytest.raises(SemanticValidationError) as caught:
            validate(value)
        assert caught.value.validation_details == {
            "field": "supporting_evidence_ids",
            "actual": ["passage-0"],
            "expected": ["e0-0", "e0-1"],
        }
        return value.model_copy(update={"supporting_evidence_ids": ["e0-0"]})

    c.model = wrong_reference
    await answers.assess_questions(c, ProjectResearchConfig())


def test_retained_selection_prioritizes_selected_passages_and_reused_evidence(monkeypatch):
    c, rows, _, _ = answer_controller(monkeypatch, count=40)
    for number, row in enumerate(rows):
        for n, link in enumerate(row["evidence"]):
            link.update(id=f"e{number}-{n}", passage_id=f"p{number}")
    c.continuation = {
        "retained_only": True,
        "passage_ids": ["p0"],
        "existing_evidence_ids": ["e1-0"],
    }
    context, manifest, _ = answers._selection(c, "r0", c.requirements["r0"], rows, [])
    assert manifest["selected_support_claim_ids"][:2] == ["0", "1"]
    assert all("claim_id" not in r for r in context["support"] + context["provisional_index"])
    assert {"e0-0", "e1-0"} <= set(manifest["selected_support_evidence_ids"])
    assert context["acquisition_authorized"] is False


async def test_coverage_context_overflow_defers_only_that_question(monkeypatch):
    from research_engine.providers.diagnostics import ApplicationContextError

    c, _, _, _ = answer_controller(monkeypatch, count=2)
    model = c.model

    async def overflow(key, role, schema, context, *, validate):
        if context["requirement_id"] == "r0":
            raise ApplicationContextError("Recorded correction exceeded context", 60050, 60000)
        return await model(key, role, schema, context, validate=validate)

    c.model = overflow
    coverage = await answers.assess_questions(c, ProjectResearchConfig())
    by_key = {r["requirement_id"]: r for r in coverage["requirements"]}
    assert by_key["r0"]["reassessment_incomplete"]
    assert by_key["r1"]["supporting_evidence_ids"]
    assert not coverage["complete"]
