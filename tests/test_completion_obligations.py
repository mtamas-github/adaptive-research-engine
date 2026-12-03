"""Methodological checks over recorded sources; all search records below are simulated."""

from __future__ import annotations

import pytest
from test_third_benchmark_completion import recorded_first_frontier, replay_coverage

from research_engine.agents.acquisition import SearchQuery
from research_engine.services import answers


async def test_retained_examination_never_satisfies_explicit_independent_search(monkeypatch):
    c, pc, rows, passages = await recorded_first_frontier()
    calls, _ = replay_coverage(monkeypatch, c, rows, passages)
    recorded = c.model

    async def examined(*args, **kwargs):
        # SIMULATED new contract field, not an assertion added to the saved verdict.
        value = await recorded(*args, **kwargs)
        return value.model_copy(update={"disconfirmation_examined": True})

    c.model = examined
    strict = await answers.assess_questions(c, pc)
    assert strict["criteria_satisfied"] and not strict["complete"]
    assert all(ctx["assessment_policy"]["independent_contrary_search_required"] for ctx in calls)
    assert [o["kind"] for o in strict["methodology_obligations"] if not o["satisfied"]] == [
        "disconfirmation_search",
        "disconfirmation_search",
    ]
    assert not c.search_uses
    c.config.require_disconfirmation = False
    retained = await answers.assess_questions(c, pc)
    assert retained["complete"]
    assert all(o["satisfied"] for o in retained["methodology_obligations"])
    assert len(calls) == 2  # Policy check changes; accepted factual answers need no new model.


async def test_retained_review_is_not_assumed_when_no_exam_record_exists(monkeypatch):
    c, pc, rows, passages = await recorded_first_frontier()
    c.config.require_disconfirmation = False
    replay_coverage(monkeypatch, c, rows, passages)
    coverage = await answers.assess_questions(c, pc)
    assert coverage["criteria_satisfied"] and not coverage["complete"]
    assert all(
        o["kind"] == "retained_disconfirmation"
        for o in coverage["methodology_obligations"]
        if not o["satisfied"]
    )


async def test_explicit_discovery_language_is_separate_from_processed_material(monkeypatch):
    c, pc, rows, passages = await recorded_first_frontier()
    pc.methodology.required_search_languages = ["en"]
    calls, _ = replay_coverage(monkeypatch, c, rows, passages)
    coverage = await answers.assess_questions(c, pc)
    by_kind = {o["kind"]: o for o in coverage["methodology_obligations"]}
    assert by_kind["evidence_language"]["satisfied"]
    assert not by_kind["search_language"]["satisfied"]
    assert calls[0]["assessment_policy"]["required_search_languages"] == ["en"]
    # SIMULATED durable search use for checking the completion rule only. It is
    # never written to research/accounting tables and creates no provider dispatch.
    query = SearchQuery(
        query="SIMULATED contrary-original discovery request",
        requirement_ids=["req-1", "req-2"],
        language="en",
        jurisdiction="Global",
        source_type="original",
        intent="disconfirm",
    )
    c.search_uses = {"SIMULATED-dispatch": [query]}
    c.queries = {"SIMULATED-dispatch": query}
    complete = await answers.assess_questions(c, pc)
    assert complete["complete"] and complete["stop_reason"] == "coverage_satisfied"
    assert len(calls) == 2


async def test_invalid_discovery_configuration_fails_before_model(monkeypatch):
    c, pc, rows, passages = await recorded_first_frontier()
    pc.methodology.required_search_languages = ["hu"]
    calls, _ = replay_coverage(monkeypatch, c, rows, passages)
    with pytest.raises(ValueError, match="configured scope language IDs"):
        await answers.assess_questions(c, pc)
    assert not calls


async def test_supported_answer_with_material_gap_still_requires_correction(monkeypatch):
    c, pc, rows, passages = await recorded_first_frontier()
    from test_third_benchmark_completion import saved

    replay_coverage(monkeypatch, c, rows, passages)

    async def invalid(key, role, schema, context, *, validate):
        raw = saved("coverage-req-2-response-1.json")
        raw["requirement_id"] = context["requirement_id"]
        raw["supporting_evidence_ids"] = [context["support"][0]["evidence"][0]["id"]]
        value = schema.model_validate(raw)
        validate(value)
        return value

    c.model = invalid
    with pytest.raises(ValueError, match="material unresolved gaps"):
        await answers.assess_questions(c, pc)
