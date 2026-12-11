"""Recoverable failures still produce the best report the persisted knowledge allows
(plan §4.4, §5.3, §5.4). Persist, then reload, then report."""

from __future__ import annotations

from decimal import Decimal

from pipeline_fakes import (
    FakeWeb,
    ScriptedModel,
    assess_from_evidence,
    html,
    http_error,
    invalid_json,
    plan_queries,
    write_per_evidence,
)
from pipeline_harness import HITEL, LOANS, PERMITTED, PHASE_3, handlers, two_page_web

from research_engine.pipeline.errors import ProviderError
from research_engine.pipeline.loop import run
from research_engine.pipeline.outcome import CriterionStatus, ReportKind, StopReason

pytestmark = PHASE_3


def staged_web() -> FakeWeb:
    """English page answers c1; Hungarian page answers c2 (found in round 2)."""
    return FakeWeb(
        pages={
            LOANS: html("Loans", "Loans up to 50 million HUF [c1]."),
            HITEL: html("Hitel", "Kamat 3 százalék [c2]."),
        },
        results_by_language={"en": [LOANS]},
        results_by_term={"kamat": [HITEL]},
    )


def staged_handlers(**overrides):
    """Round 1 plans the English search; c2's gap is planned again in round 2."""
    return handlers(
        planner=[plan_queries(("loans", "en")), plan_queries(("hitel kamat", "hu"))],
        **overrides,
    )


async def test_budget_limit_stops_research_but_the_report_uses_the_reserve(harness):
    model = ScriptedModel(
        staged_handlers(),
        # Round-2 extraction alone costs ~$0.30 at $1/M, the whole research share.
        tokens_by_role={"extractor": [(1_000, 200), (1_000, 300_000)]},
    )

    outcome = await run(
        harness.brief(max_usd=Decimal("0.40")), harness.deps(model, staged_web(), price=1.0)
    )

    assert outcome.stop is StopReason.RESOURCE_LIMIT
    assert model.count("writer") >= 1
    assert outcome.criteria["c1"].status is CriterionStatus.ANSWERED
    assert outcome.report in {ReportKind.NARRATIVE, ReportKind.PARTIAL_NARRATIVE}


async def test_limit_during_verification_keeps_persisted_verdicts(harness):
    model = ScriptedModel(
        staged_handlers(), tokens_by_role={"verifier": [(1_000, 200), (1_000, 300_000)]}
    )

    outcome = await run(
        harness.brief(max_usd=Decimal("0.40")), harness.deps(model, staged_web(), price=1.0)
    )

    assert outcome.stop is StopReason.RESOURCE_LIMIT
    assert outcome.verified_links >= 2  # both rounds' verdicts were persisted
    assert "Kamat 3" in outcome.report_markdown  # round-2 knowledge reached the report


async def test_report_uses_persisted_knowledge_after_a_provider_failure(harness):
    """The assessor never answers; verified evidence persisted before it still reaches the report."""
    model = ScriptedModel(handlers(assessor=http_error(503)))

    outcome = await run(harness.brief(), harness.deps(model, two_page_web()))

    assert outcome.stop is StopReason.PROVIDER_UNAVAILABLE
    assert outcome.verified_links >= 1
    assert model.count("writer") >= 1
    assert "50 million HUF" in outcome.report_markdown


async def test_writer_failure_keeps_the_research_outcome(harness):
    model = ScriptedModel(handlers(writer=http_error(503)))

    outcome = await run(harness.brief(), harness.deps(model, two_page_web()))

    assert outcome.stop is StopReason.ANSWERED
    assert all(c.status is CriterionStatus.ANSWERED for c in outcome.criteria.values())
    assert outcome.report is ReportKind.FALLBACK
    assert "50 million HUF" in outcome.report_markdown


async def test_writer_invalid_twice_falls_back_to_cited_rendering(harness):
    model = ScriptedModel(handlers(writer=[invalid_json(), invalid_json()]))

    outcome = await run(harness.brief(), harness.deps(model, two_page_web()))

    assert model.count("writer") == 2  # one call plus one correction
    assert outcome.report is ReportKind.FALLBACK
    assert "50 million HUF" in outcome.report_markdown


async def test_invalid_statements_are_dropped_individually(harness):
    pages = {
        f"https://{PERMITTED}/p{i}": html(f"P{i}", f"Distinct fact number {i} [c1] [c2].")
        for i in range(4)
    }
    web = FakeWeb(pages=pages, results_by_language={"en": list(pages), "hu": list(pages)})
    model = ScriptedModel(handlers(writer=write_per_evidence(invalid=2)))

    outcome = await run(harness.brief(), harness.deps(model, web))

    assert outcome.rejected_statements == 2
    assert model.count("writer") == 1  # valid siblings accepted: no correction
    assert outcome.report is ReportKind.NARRATIVE


async def test_large_assessment_is_split_but_stays_one_logical_assessment(harness):
    long_text = "Detailed fixture criterion requiring a long description. " * 7  # ~400 chars
    model = ScriptedModel(handlers(planner=plan_queries(("loans", "en"), ("hitel", "hu"))))

    outcome = await run(
        harness.brief(criteria=(long_text + "one", long_text + "two")),
        harness.deps(model, two_page_web(), profiles={"assessor": {"max_context_chars": 1000}}),
    )

    assert model.count("assessor") >= 2
    assert outcome.rounds == 1
    assert not any(c.stale for c in outcome.criteria.values())
    assert outcome.stop is StopReason.ANSWERED


async def test_packing_failure_marks_the_criterion_stale_and_still_reports(harness):
    """R01: a criterion too large for the assessor context degrades alone."""
    too_long = "An irreducibly long criterion description. " * 40  # ~1,700 chars

    outcome = await run(
        harness.brief(criteria=(too_long, "Short criterion")),
        harness.deps(
            ScriptedModel(handlers()),
            two_page_web(),
            profiles={"assessor": {"max_context_chars": 1000}},
        ),
    )

    assert outcome.criteria["c1"].stale
    assert not outcome.criteria["c2"].stale
    assert outcome.criteria["c2"].status is CriterionStatus.ANSWERED
    assert outcome.report is not ReportKind.NONE


async def test_a_criterion_missing_from_the_response_stays_stale(harness):
    model = ScriptedModel(handlers(assessor=assess_from_evidence(omit=["c2"])))

    outcome = await run(harness.brief(), harness.deps(model, two_page_web()))

    assert set(outcome.criteria) == {"c1", "c2"}  # never dropped
    assert outcome.criteria["c2"].stale
    assert outcome.criteria["c1"].status is CriterionStatus.ANSWERED
    assert outcome.report is not ReportKind.NONE


async def test_search_unavailable_ends_with_an_honest_report(harness):
    web = two_page_web()
    web.search_always_fails = ProviderError("HTTP 503", retryable=True, status=503)
    model = ScriptedModel(handlers())

    outcome = await run(harness.brief(), harness.deps(model, web))

    assert outcome.stop is StopReason.PROVIDER_UNAVAILABLE
    assert outcome.report is ReportKind.NO_EVIDENCE
    assert model.count("writer") == 0


async def test_time_limit_refuses_dispatch_before_any_call(harness):
    model = ScriptedModel(handlers())

    outcome = await run(harness.brief(max_active_seconds=20), harness.deps(model, FakeWeb()))

    assert model.calls == []  # profile timeout (30 s) never fits the 20 s allowance
    assert outcome.stop is StopReason.RESOURCE_LIMIT
    assert outcome.report is ReportKind.NO_EVIDENCE
