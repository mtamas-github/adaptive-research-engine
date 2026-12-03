"""Completion routing with fictional verdicts and isolated durable state only."""

from __future__ import annotations

import copy

import pytest
from test_acquisition_controller import controller as controller
from test_acquisition_controller import query

from research_engine.acquisition_resources_config import ResearchStagePolicy
from research_engine.project_config import ProjectResearchConfig
from research_engine.services import acquisition
from research_engine.services.acquisition import answers_improved, load_question_state


def supported(c, *, complete=False, queries=()):
    return {
        "complete": complete,
        "criteria_satisfied": True,
        "requirements": [
            {
                "requirement_id": key,
                "state": "supported",
                "satisfied": True,
                "provisional_answer": "SIMULATED supported answer for routing only",
                "gaps": [],
                "additional_research_justified": False,
            }
            for key in c.requirements
        ],
        "methodology_obligations": [
            {
                "key": "contrary-search",
                "kind": "disconfirmation_search",
                "satisfied": complete,
                "detail": "SIMULATED mandatory search obligation",
            }
        ],
        "question_gaps": [],
        "followup_queries": [q.model_dump(mode="json") for q in queries],
        "gaps": [] if complete else ["SIMULATED mandatory contrary search not performed"],
        "stop_reason": "coverage_satisfied" if complete else "requirements_unresolved",
    }


async def prepare(c, monkeypatch, coverage, frontier):
    policy = ResearchStagePolicy(enabled=True)
    policy.stages["criticism"].max_model_calls = 0
    c.config.question_driven = policy
    await c.checkpoint(
        "acquisition_question_state",
        {
            "known_sources_prepared": True,
            "coverage": coverage,
            "pending_processing": [frontier],
            "gap_leads": [],
        },
    )

    async def inputs(*args, **kwargs):
        c.inputs = {"document_manifests": []}

    async def forbidden(*args, **kwargs):
        raise AssertionError("Supported answers must not trigger unrelated processing or calls")

    async def report(c, coverage, *args, **kwargs):
        return "SIMULATED report retaining supported answers and explicit methodology obligations"

    async def refresh(*args, **kwargs):
        return copy.deepcopy(coverage)

    monkeypatch.setattr(c, "load_inputs", inputs)
    monkeypatch.setattr(acquisition.answers, "assess_questions", refresh)
    monkeypatch.setattr(acquisition.answers, "render_answer_report", report)
    monkeypatch.setattr(acquisition.evidence, "extract", forbidden)
    monkeypatch.setattr(acquisition.evidence, "verify", forbidden)


def frontier(c, *, mandatory=False):
    return {
        "document_ids": [],
        "requirement_ids": list(c.requirements),
        "focus_text": "SIMULATED existing source material",
        "provided_known": True,
        "methodology_required": mandatory,
    }


async def test_supported_criteria_do_not_resume_irrelevant_pending_frontier(
    controller, monkeypatch
):
    c = controller
    pending = frontier(c)
    await prepare(c, monkeypatch, supported(c), pending)
    outcome = await c.run({}, [], ProjectResearchConfig())
    state = await load_question_state(c)
    assert not outcome.complete and not outcome.technical_failure
    assert outcome.coverage["criteria_satisfied"]
    assert outcome.coverage["stop_reason"] == "methodology_obligations_unmet"
    assert state["pending_processing"] == [pending]
    assert not c.engine.search_client.calls and not c.engine.acquisition_retriever.calls


async def test_complete_criteria_and_methodology_stop_with_material_preserved(
    controller, monkeypatch
):
    c = controller
    pending = frontier(c)
    await prepare(c, monkeypatch, supported(c, complete=True), pending)
    outcome = await c.run({}, [], ProjectResearchConfig())
    state = await load_question_state(c)
    assert outcome.complete and not outcome.technical_failure
    assert outcome.coverage["stop_reason"] == "coverage_satisfied"
    assert state["pending_processing"] == [pending]
    assert not c.engine.search_client.calls and not c.engine.acquisition_retriever.calls


@pytest.mark.parametrize("obligation", ["disconfirm", "search_language"])
async def test_mandatory_search_can_complete_without_rejudging_unchanged_answers(
    controller, monkeypatch, obligation
):
    c = controller
    c.config.require_jurisdiction_coverage = False
    q = query().model_copy(
        update={"intent": "disconfirm" if obligation == "disconfirm" else "original"}
    )
    pc = ProjectResearchConfig.model_validate(
        {"methodology": {"required_search_languages": ["en"]}}
        if obligation == "search_language"
        else {}
    )
    pending = frontier(c)
    await prepare(c, monkeypatch, supported(c, queries=[q]), pending)
    calls = []

    async def extract(*args, **kwargs):
        calls.append("extract_acquired_contrary_material")
        return {"pending_available": 0}

    async def verify(*args, **kwargs):
        calls.append("verify_acquired_contrary_material")
        return {"remaining_selected_links": 0}

    async def assess(*args, **kwargs):
        calls.append("refresh_obligations_without_paid_model")
        return supported(c, complete=bool(c.queries), queries=[] if c.queries else [q])

    monkeypatch.setattr(acquisition.evidence, "extract", extract)
    monkeypatch.setattr(acquisition.evidence, "verify", verify)
    monkeypatch.setattr(acquisition.answers, "assess_questions", assess)
    outcome = await c.run({}, [], pc)
    state = await load_question_state(c)
    assert outcome.complete and not outcome.technical_failure
    assert outcome.coverage["stop_reason"] == "coverage_satisfied"
    assert len(c.engine.search_client.calls) == 1
    assert not c.engine.acquisition_retriever.calls  # Fictional search returned no documents.
    assert calls == ["refresh_obligations_without_paid_model"] * 2
    assert state["pending_processing"] == [pending]


async def test_evidence_language_requirement_alone_does_not_schedule_search(
    controller, monkeypatch
):
    c = controller
    c.config.require_language_coverage = True
    c.config.require_jurisdiction_coverage = False
    pending = frontier(c)
    coverage = supported(c, queries=[query()])
    await prepare(c, monkeypatch, coverage, pending)
    outcome = await c.run({}, [], ProjectResearchConfig())
    assert not outcome.complete and not outcome.technical_failure
    assert outcome.coverage["stop_reason"] == "methodology_obligations_unmet"
    assert not c.engine.search_client.calls
    state = await load_question_state(c)
    assert state["pending_processing"] == [pending]
    assert len(state["deferred_queries"]) == 1


async def test_crash_recovery_preserves_required_processing_after_mandatory_search(
    controller, monkeypatch
):
    c = controller
    await prepare(c, monkeypatch, supported(c), frontier(c, mandatory=True))
    calls = []

    async def extract(*args, **kwargs):
        calls.append("extract")
        return {"pending_available": 0}

    async def verify(*args, **kwargs):
        calls.append("verify")
        return {"remaining_selected_links": 0}

    async def assess(*args, **kwargs):
        return supported(c, complete=True)

    monkeypatch.setattr(acquisition.evidence, "extract", extract)
    monkeypatch.setattr(acquisition.evidence, "verify", verify)
    monkeypatch.setattr(acquisition.answers, "assess_questions", assess)
    outcome = await c.run({}, [], ProjectResearchConfig())
    assert outcome.complete and calls == ["extract", "verify"]
    assert not c.engine.search_client.calls and not c.engine.acquisition_retriever.calls
    assert not (await load_question_state(c))["pending_processing"]


def test_methodological_progress_does_not_require_more_claims():
    before = {"methodology_obligations": [{"key": "disconfirm", "satisfied": False}]}
    after = copy.deepcopy(before)
    after["methodology_obligations"][0]["satisfied"] = True
    assert answers_improved(before, after)
    assert not answers_improved(after, after)
