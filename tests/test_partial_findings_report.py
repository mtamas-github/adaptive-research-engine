"""No-provider regression checks for current verified findings in partial reports."""

from __future__ import annotations

import copy

import pytest
from test_canonical_evidence_answers import answer_controller

from research_engine.project_config import ProjectResearchConfig
from research_engine.services import answers
from research_engine.services.budgets import BudgetExhausted


async def unavailable(*args, **kwargs):
    raise BudgetExhausted("SIMULATED final coverage call allowance exhausted")


async def stale_coverage(monkeypatch, *, count=2):
    c, rows, calls, checkpoints = answer_controller(monkeypatch, count=count)
    retained = copy.deepcopy(rows)
    rows.clear()
    await answers.assess_questions(c, ProjectResearchConfig(), phase="initial")
    for item in c.question_coverage_progress["requirements"]:
        item["provisional_answer"] = "No retained original was supplied before acquisition."
        item["gaps"][0]["human_only"] = True
        item["gaps"][0]["text"] = (
            "NOAA has no processing permission; manual licensing review required."
        )
    c.question_coverage_progress["gaps"] = [
        gap["text"] for item in c.question_coverage_progress["requirements"] for gap in item["gaps"]
    ]
    rows.extend(retained)
    c.model = unavailable
    coverage = await answers.assess_questions(c, ProjectResearchConfig())
    return c, rows, calls, checkpoints, coverage


async def test_final_limit_reports_new_verified_findings_without_obsolete_answers(monkeypatch):
    c, rows, calls, _, coverage = await stale_coverage(monkeypatch)
    before = copy.deepcopy(rows)
    report = await answers.render_answer_report(c, coverage)
    assert not coverage["complete"] and all(
        not item["satisfied"] for item in coverage["requirements"]
    )
    assert len(calls) == 4  # Final rendering/deferral dispatches no provider operation.
    assert "Status: **reassessment pending; requirement not declared satisfied**" in report
    assert "The previous assessment predates these findings" in report
    assert "Earlier answers and gap observations remain in execution/report history" in report
    assert "requirement-level reassessment and complete coverage remain pending" in report
    assert "**Human follow-up required.**" not in report
    assert "No retained original was supplied" not in report
    assert "NOAA has no processing permission" not in report
    assert "manual licensing review required" not in report
    assert "DETAILED-CORPUS-CLAIM-" in report
    assert all(
        item["provisional_answer"] == "No retained original was supplied before acquisition."
        for item in coverage["requirements"]
    )
    assert "[E:e0-0]" in report and "https://original.example.org/0" in report
    assert "passage `passage-0`, document `document-0`" in report
    assert "does not establish complete coverage" in report
    assert rows == before


async def test_partial_fallback_excludes_irrelevant_inferred_held_and_opposed_claims(monkeypatch):
    c, rows, _, _, coverage = await stale_coverage(monkeypatch, count=1)
    original = rows[0]
    for number, kind in enumerate(("irrelevant", "inference", "held", "unsupported", "disputed")):
        row = copy.deepcopy(original)
        row["id"], row["text"] = f"reject-{number}", f"EXCLUDED-{kind}"
        for index, e in enumerate(row["evidence"]):
            e["id"] = f"reject-link-{number}-{index}"
        if kind == "irrelevant":
            row["requirement_ids"] = ["other-question"]
        elif kind == "inference":
            row["kind"] = "inference"
        elif kind == "held":
            for e in row["evidence"]:
                e.update(status="ineligible", policy_scope_hold={"reason": "Not permitted"})
        elif kind == "unsupported":
            for e in row["evidence"]:
                e["status"] = "unsupported"
        else:
            row["status"] = "disputed"
            row["evidence"][1]["stance"] = "opposing"
        rows.append(row)
    report = await answers.render_answer_report(c, coverage)
    assert "DETAILED-CORPUS-CLAIM-0" in report
    assert "EXCLUDED-" not in report
    assert "reject-link-" not in report
    assert not coverage["complete"]


async def test_unchanged_verified_support_keeps_prior_answer_without_claim_appendix(monkeypatch):
    c, _, _, _ = answer_controller(monkeypatch, count=2)
    await answers.assess_questions(c, ProjectResearchConfig())
    c.model = unavailable
    coverage = await answers.assess_questions(c, ProjectResearchConfig())
    report = await answers.render_answer_report(c, coverage)
    assert "SIMULATED provisional technical answer" in report
    assert all(
        r["assessment_status"] == "partial_assessment_reused" for r in coverage["requirements"]
    )
    assert "Previous assessment (stale;" not in report
    assert "DETAILED-CORPUS-CLAIM-" not in report


async def test_no_previous_assessment_still_reports_current_verified_findings(monkeypatch):
    c, _, _, _ = answer_controller(monkeypatch, count=1)
    c.model = unavailable
    coverage = await answers.assess_questions(c, ProjectResearchConfig())
    assert all(item["reassessment_incomplete"] for item in coverage["requirements"])
    report = await answers.render_answer_report(c, coverage)
    assert "DETAILED-CORPUS-CLAIM-0" in report and "[E:e0-0]" in report
    assert "Previous assessment (stale;" not in report
    assert not coverage["complete"] and all(
        not item["satisfied"] for item in coverage["requirements"]
    )


async def test_fallback_selection_stays_bounded_and_discloses_remaining_records(monkeypatch):
    c, _, _, _, coverage = await stale_coverage(monkeypatch, count=40)
    report = await answers.render_answer_report(c, coverage)
    assert report.count("DETAILED-CORPUS-CLAIM-") <= 12 * len(c.requirements)
    assert "Additional relevant records remain in the detailed export" in report
    assert "not an exhaustive review" in report


async def test_complete_assessment_does_not_add_fallback_or_downgrade_status(monkeypatch):
    c, _, _, _ = answer_controller(monkeypatch, count=1)
    coverage = await answers.assess_questions(c, ProjectResearchConfig())
    coverage["complete"] = True
    for item in coverage["requirements"]:
        item.update(state="supported", satisfied=True)
    report = await answers.render_answer_report(c, coverage)
    assert report.startswith("# Research requirements supported")
    assert "DETAILED-CORPUS-CLAIM-" not in report
    assert "reassessment pending" not in report


async def test_bounded_initial_coverage_preserves_final_phase_metadata(monkeypatch):
    c, _, calls, _ = answer_controller(monkeypatch, count=0)
    initial = await answers.assess_questions(
        c, ProjectResearchConfig(), phase="initial", max_requests=1
    )
    assert len(calls) == 1
    assert calls[0][3]["_coverage_phase"] == "initial"
    assert calls[0][3]["_coverage_required_calls"] == len(c.requirements)
    assert initial["stop_reason"] == "initial_assessment_deferred"
    assert initial["assessment_phase"] == "initial"
    assert not initial["complete"]
    final = await answers.assess_questions(c, ProjectResearchConfig())
    assert len(calls) == len(c.requirements)
    assert all(call[3]["_coverage_phase"] == "final" for call in calls[1:])
    assert final["assessment_phase"] == "final"


async def test_invalid_coverage_phase_does_not_call_provider(monkeypatch):
    c, _, calls, _ = answer_controller(monkeypatch, count=0)
    with pytest.raises(ValueError, match="Coverage phase"):
        await answers.assess_questions(c, ProjectResearchConfig(), phase="other")
    assert calls == []
