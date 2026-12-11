"""Every physical dispatch is admitted and accounted once; permissions, integrity and
project isolation hold (plan §5.1, §5.2)."""

from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from pipeline_fakes import (
    FakeWeb,
    Page,
    ScriptedModel,
    SimulatedCrash,
    assess_from_evidence,
    html,
    http_error,
    invalid_json,
    plan_queries,
    write_per_evidence,
)
from pipeline_harness import DENIED, PERMITTED, PHASE_3, handlers, two_page_web

from research_engine.pipeline.brief import Mode
from research_engine.pipeline.loop import run
from research_engine.pipeline.outcome import ReportKind, StopReason

pytestmark = PHASE_3


async def test_rate_limit_is_retried_as_a_separate_admitted_dispatch(harness):
    model = ScriptedModel(handlers(planner=[http_error(429), plan_queries(("loans", "en"))]))
    web = two_page_web()

    outcome = await run(harness.brief(), harness.deps(model, web))

    assert model.count("planner") == 2
    assert outcome.dispatches == len(model.calls) + len(web.searches)
    assert outcome.report is not ReportKind.NONE


async def test_a_retry_that_fails_admission_is_not_dispatched(harness):
    """Research may use one model dispatch; the 429 consumes it, so the retry is refused."""
    model = ScriptedModel(handlers(planner=[http_error(429), plan_queries(("loans", "en"))]))

    outcome = await run(
        harness.brief(max_model_dispatches=9, report_dispatches=8),
        harness.deps(model, two_page_web()),
    )

    assert model.count("planner") == 1
    assert outcome.stop is StopReason.RESOURCE_LIMIT


async def test_a_correction_that_fails_admission_is_not_dispatched(harness):
    """The first writer call leaves too little of the $0.05 ceiling for a correction."""
    model = ScriptedModel(
        handlers(writer=[invalid_json(), write_per_evidence()]),
        tokens_by_role={"writer": [(1_000, 40_000)]},
    )

    outcome = await run(
        harness.brief(max_usd=Decimal("0.05")), harness.deps(model, two_page_web(), price=1.0)
    )

    assert model.count("writer") == 1
    assert outcome.report is ReportKind.FALLBACK


async def test_an_interrupted_dispatch_is_charged_and_settled_once(harness):
    run_id = uuid.uuid4()
    first = ScriptedModel(handlers(), crash_on=("extractor", 1))
    with pytest.raises(SimulatedCrash):
        await run(harness.brief(), harness.deps(first, two_page_web()), run_id=run_id)

    resumed = await run(
        harness.brief(), harness.deps(ScriptedModel(handlers()), two_page_web()), run_id=run_id
    )
    assert resumed.charged_exposure_usd > 0  # the lost extractor dispatch is never free

    model = ScriptedModel(handlers())
    again = await run(harness.brief(), harness.deps(model, FakeWeb()), run_id=run_id)
    assert model.calls == []
    assert (again.spend_usd, again.charged_exposure_usd) == (
        resumed.spend_usd,
        resumed.charged_exposure_usd,
    )


async def test_a_denied_host_is_never_fetched(harness):
    url = f"https://{DENIED}/agri-loan"
    web = FakeWeb(
        pages={url: html("Loan", "Rate 3% [c1] [c2]")},
        results_by_language={"en": [url], "hu": [url]},
    )
    model = ScriptedModel(handlers(assessor=assess_from_evidence([("loan terms", "en")])))

    outcome = await run(harness.brief(), harness.deps(model, web))

    assert web.fetches == []
    assert model.count("extractor") == 0
    assert outcome.stop is StopReason.NO_USEFUL_ACTION
    assert outcome.report is ReportKind.NO_EVIDENCE
    assert DENIED in outcome.dossier_markdown and DENIED not in outcome.report_markdown
    assert outcome.review_reason is None


async def test_a_redirect_to_a_denied_host_is_not_retained(harness):
    start, target = f"https://{PERMITTED}/moved", f"https://{DENIED}/terms"
    web = FakeWeb(
        pages={start: Page("", redirect_to=target), target: html("Terms", "Rate 3% [c1] [c2]")},
        results_by_language={"en": [start], "hu": [start]},
    )
    model = ScriptedModel(handlers())

    outcome = await run(harness.brief(), harness.deps(model, web))

    assert outcome.documents == 0
    assert model.count("extractor") == 0
    assert "Rate 3%" not in outcome.report_markdown
    assert DENIED in outcome.dossier_markdown and DENIED not in outcome.report_markdown


async def test_tampered_retained_material_fails_closed(harness):
    run_id = uuid.uuid4()
    first = ScriptedModel(handlers(), crash_on=("writer", 1))
    with pytest.raises(SimulatedCrash):
        await run(harness.brief(), harness.deps(first, two_page_web()), run_id=run_id)
    for path in harness.storage.rglob("*"):
        if path.is_file():
            path.write_bytes(path.read_bytes() + b"tampered")

    outcome = await run(
        harness.brief(), harness.deps(ScriptedModel(handlers()), FakeWeb()), run_id=run_id
    )

    assert outcome.stop is StopReason.INTEGRITY_FAILURE
    assert outcome.review_reason and "integrity" in outcome.review_reason.lower()
    assert outcome.report in {ReportKind.NO_EVIDENCE, ReportKind.NONE}
    assert "50 million HUF" not in outcome.report_markdown


async def test_knowledge_never_crosses_projects(harness, other_project):
    await run(harness.brief(), harness.deps(ScriptedModel(handlers()), two_page_web()))

    model = ScriptedModel(handlers())
    synthesis = await run(
        harness.brief(mode=Mode.SYNTHESIS_ONLY, project=other_project),
        harness.deps(model, FakeWeb()),
    )
    retained = await run(
        harness.brief(mode=Mode.RETAINED_ONLY, project=other_project),
        harness.deps(model, FakeWeb()),
    )

    assert model.calls == []
    for outcome in (synthesis, retained):
        assert outcome.report is ReportKind.NO_EVIDENCE
        assert "50 million HUF" not in outcome.report_markdown
