"""The boundary fakes and contract types themselves. No database needed."""

from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from pipeline_fakes import (
    FakeWeb,
    ScriptedModel,
    SimulatedCrash,
    assess_from_evidence,
    extract_each_passage,
    html,
    http_error,
    plan_nothing,
    plan_queries,
    verify_all,
    write_per_evidence,
)

from research_engine.pipeline import errors
from research_engine.pipeline.brief import Action, Brief, Criterion, Limits, Mode, SourcePolicy
from research_engine.pipeline.schemas import (
    ExtractionChoices,
    ResearchNarrative,
    ResearchPlan,
    RoundAssessment,
    VerificationChoices,
)

CRITERIA = [{"id": "c1", "text": "One"}, {"id": "c2", "text": "Two"}]


def test_no_pipeline_error_is_a_value_error():
    for name in dir(errors):
        value = getattr(errors, name)
        if isinstance(value, type) and issubclass(value, errors.EngineError):
            assert not issubclass(value, ValueError), name


def test_source_policy_denies_before_permitting():
    policy = SourcePolicy(
        permitted_hosts=frozenset({"example.gov"}), denied_hosts=frozenset({"bad.example.gov"})
    )
    assert policy.permits("www.example.gov")
    assert policy.permits("stats.example.gov")
    assert not policy.permits("bad.example.gov")
    assert not policy.permits("example.com")


def test_brief_rejects_invalid_limits_and_criteria():
    with pytest.raises(errors.ConfigError):
        Limits(max_usd=Decimal("0"), max_active_seconds=10, max_rounds=1)

    with pytest.raises(errors.ConfigError):
        Brief(
            project_id=uuid.uuid4(),
            question="q",
            criteria=(Criterion("c1", "a"), Criterion("c1", "b")),
            required_languages=("en",),
            jurisdiction=None,
            source_policy=SourcePolicy(permitted_hosts=frozenset()),
            limits=Limits(max_usd=Decimal("1"), max_active_seconds=10, max_rounds=1),
        )


def test_modes_permit_only_their_actions():
    assert all(Mode.FULL.permits(action) for action in Action)
    assert {a for a in Action if Mode.RETAINED_ONLY.permits(a)} == {
        Action.EXTRACT,
        Action.VERIFY,
        Action.ASSESS,
        Action.WRITE,
    }
    assert {a for a in Action if Mode.SYNTHESIS_ONLY.permits(a)} == {Action.WRITE}


def test_report_reserve_must_leave_room_for_research():
    with pytest.raises(errors.ConfigError):
        Limits(max_usd=Decimal("1"), max_active_seconds=10, report_dispatches=60)
    with pytest.raises(errors.ConfigError):
        Limits(max_usd=Decimal("1"), max_active_seconds=10, report_reserve_fraction=Decimal("1"))


def test_brief_fingerprint_changes_with_mode_and_ignores_set_order():
    def brief(mode: Mode, hosts: tuple[str, ...]) -> Brief:
        return Brief(
            project_id=uuid.UUID(int=1),
            question="q",
            criteria=(Criterion("c1", "a"),),
            required_languages=("en",),
            jurisdiction=None,
            source_policy=SourcePolicy(permitted_hosts=frozenset(hosts)),
            limits=Limits(max_usd=Decimal("1"), max_active_seconds=10),
            mode=mode,
        )

    assert brief(Mode.FULL, ("a", "b")).fingerprint() == brief(Mode.FULL, ("b", "a")).fingerprint()
    assert brief(Mode.FULL, ("a",)).fingerprint() != brief(Mode.RETAINED_ONLY, ("a",)).fingerprint()


async def test_reply_builders_produce_valid_schema_json():
    model = ScriptedModel(
        {
            "planner": plan_queries(("loans", "en")),
            "extractor": extract_each_passage(),
            "verifier": verify_all(),
            "assessor": assess_from_evidence(),
            "writer": write_per_evidence(invalid=1),
        }
    )
    plan = ResearchPlan.model_validate_json(
        (await model.complete("planner", {"criteria": CRITERIA}, ResearchPlan)).text
    )
    assert plan.queries[0].criterion_ids == ["c1", "c2"]

    extraction = ExtractionChoices.model_validate_json(
        (
            await model.complete(
                "extractor",
                {"criteria": CRITERIA, "passages": [{"ref": "P1", "text": "Fact [c2]"}]},
                ExtractionChoices,
            )
        ).text
    )
    assert extraction.claims[0].requirement_ids == ["c2"]
    assert extraction.claims[0].references[0].passage_id == "P1"

    verdicts = VerificationChoices.model_validate_json(
        (await model.complete("verifier", {"links": [{"ref": "E1"}]}, VerificationChoices)).text
    )
    assert verdicts.verdicts[0].evidence_id == "E1"

    evidence = [{"ref": "E1", "claim": "x", "stance": "supporting", "criterion_ids": ["c1"]}]
    assessment = RoundAssessment.model_validate_json(
        (
            await model.complete(
                "assessor", {"criteria": CRITERIA, "evidence": evidence}, RoundAssessment
            )
        ).text
    )
    states = {a.criterion_id: a for a in assessment.criteria}
    assert states["c1"].state == "answered"
    assert states["c2"].state == "unanswered"
    assert states["c2"].gaps[0].text == "No supporting evidence"

    narrative = ResearchNarrative.model_validate_json(
        (
            await model.complete(
                "writer", {"criteria": CRITERIA, "evidence": evidence * 2}, ResearchNarrative
            )
        ).text
    )
    statements = narrative.sections[0]["statements"]
    assert [s["evidence_ids"] for s in statements] == [["E999"], ["E1"]]


async def test_scripted_model_sequences_errors_crashes_and_tokens():
    model = ScriptedModel(
        {"planner": [http_error(429), plan_nothing()]},
        tokens_by_role={"planner": [(1, 2), (3, None)]},
    )
    with pytest.raises(errors.ProviderError) as failure:
        await model.complete("planner", {}, ResearchPlan)
    assert failure.value.retryable and failure.value.status == 429
    reply = await model.complete("planner", {}, ResearchPlan)
    assert reply.input_tokens == 3 and not reply.usage_known
    assert model.count("planner") == 2

    crashing = ScriptedModel({"writer": write_per_evidence()}, crash_on=("writer", 1))
    with pytest.raises(SimulatedCrash):
        await crashing.complete("writer", {}, ResearchNarrative)


async def test_fake_web_search_redirects_and_missing_pages():
    web = FakeWeb(
        pages={
            "https://a.example.gov/old": html("Old", "moved"),
            "https://a.example.gov/new": html("New", "content"),
        },
        results_by_language={"en": ["https://a.example.gov/old", "https://gone.example/x"]},
    )
    web.pages["https://a.example.gov/old"].redirect_to = "https://a.example.gov/new"

    page = await web.search("q", language="en", jurisdiction=None)
    assert [h.url for h in page.hits] == ["https://a.example.gov/old"]
    fetched = await web.fetch("https://a.example.gov/old")
    assert fetched.final_url == "https://a.example.gov/new"
    assert fetched.redirect_chain == ("https://a.example.gov/old", "https://a.example.gov/new")
    assert b"content" in fetched.body
    assert (await web.fetch("https://gone.example/x")).status == 404
    assert web.languages_searched() == {"en"}
