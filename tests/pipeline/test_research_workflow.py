"""The research round: discover, process retained work, assess, stop (plan §4.2–4.3)."""

from __future__ import annotations

from dataclasses import replace

from pipeline_fakes import (
    FakeWeb,
    ScriptedModel,
    extract_each_passage,
    html,
    plan_nothing,
    plan_queries,
)
from pipeline_harness import PERMITTED, PHASE_3, acquire_without_processing, handlers, two_page_web

from research_engine.pipeline.loop import run
from research_engine.pipeline.outcome import CriterionStatus, ReportKind, StopReason

pytestmark = PHASE_3


async def test_cold_start_searches_every_required_language_without_model_queries(harness):
    """R09: the planner proposes nothing; required languages still drive discovery."""
    model, web = ScriptedModel(handlers(planner=plan_nothing())), two_page_web()

    outcome = await run(harness.brief(), harness.deps(model, web))

    assert web.languages_searched() >= {"en", "hu"}
    assert outcome.searched_languages >= {"en", "hu"}
    assert outcome.documents >= 1
    assert outcome.verified_links >= 1
    assert outcome.report in {ReportKind.NARRATIVE, ReportKind.PARTIAL_NARRATIVE}


async def test_answered_in_one_round_with_one_assessment(harness):
    model = ScriptedModel(handlers(planner=plan_queries(("loans", "en"), ("hitel", "hu"))))
    web = two_page_web()

    outcome = await run(harness.brief(), harness.deps(model, web))

    assert outcome.stop is StopReason.ANSWERED
    assert outcome.rounds == 1
    assert model.count("assessor") == 1
    assert all(c.status is CriterionStatus.ANSWERED for c in outcome.criteria.values())
    assert not any(c.stale for c in outcome.criteria.values())
    assert outcome.unprocessed_passages == 0 and outcome.unverified_links == 0
    assert outcome.report is ReportKind.NARRATIVE
    assert outcome.review_reason is None
    assert outcome.charged_exposure_usd == 0
    assert outcome.dispatches == len(model.calls) + len(web.searches)


async def test_retained_work_continues_when_there_are_no_new_queries(harness):
    """Correction 1: an empty query list does not end useful work."""
    _, _, first = await acquire_without_processing(harness)
    assert first.stop is StopReason.RESOURCE_LIMIT
    assert first.documents >= 1 and first.unprocessed_passages > 0

    model, web = ScriptedModel(handlers(planner=plan_nothing())), FakeWeb()
    outcome = await run(harness.brief(), harness.deps(model, web))

    assert web.fetches == []
    assert model.count("extractor") >= 1 and model.count("verifier") >= 1
    assert outcome.unprocessed_passages == 0
    assert outcome.criteria["c1"].status is CriterionStatus.ANSWERED
    assert "50 million HUF" in outcome.report_markdown


async def test_zero_results_stop_without_repeating_queries(harness):
    web = FakeWeb()
    model = ScriptedModel(handlers(planner=plan_queries(("loans", "en"), ("hitel", "hu"))))

    outcome = await run(harness.brief(), harness.deps(model, web))

    assert len(web.searches) == len(set(web.searches))
    # Searching was work, so it is assessed once. The planner keeps proposing only
    # searches already run, so the gaps get no new work; after the planning limit
    # they are exhausted and the run says so, instead of searching again.
    assert model.count("assessor") == 1
    # Three plannings; the third request is identical to the second, so its stored
    # reply is reused without another dispatch.
    assert model.count("planner") == 2
    assert outcome.stop is StopReason.EXHAUSTED
    assert "## Outstanding research" in outcome.report_markdown
    assert "planned approaches" in outcome.report_markdown
    assert outcome.report is ReportKind.NO_EVIDENCE
    assert model.count("writer") == 0
    assert "loans" in outcome.dossier_markdown and "hitel" in outcome.dossier_markdown


async def test_no_evidence_yet_adapts_discovery_instead_of_stopping(harness):
    """Searches that find nothing usable lead to new planning, not to a stop; the
    discovery summary reaches the planner but never counts as evidence."""
    page = f"https://{PERMITTED}/aszaly"
    web = FakeWeb(pages={page: html("A", "Drought area [c1].")}, results_by_term={"aszaly": [page]})
    model = ScriptedModel(
        handlers(planner=[plan_queries(("drought", "en")), plan_queries(("aszaly adatok", "hu"))])
    )

    outcome = await run(harness.brief(), harness.deps(model, web))

    assert ("aszaly adatok", "hu") in web.searches  # planned after an empty first round
    first = next(r for role, r in model.calls if role == "assessor")
    assert first["evidence"] == [] and "discovery" not in first
    replan = [r for role, r in model.calls if role == "planner"][1]
    assert replan["background"]["discovery"]["searches"]
    assert PERMITTED in replan["background"]["discovery"]["reviewed_publishers"]
    assert outcome.verified_links > 0


async def test_retrieval_is_balanced_across_criteria(harness):
    """M03: one criterion's results cannot fill every document slot."""
    c1_pages = {
        f"https://{PERMITTED}/yield-{i}": html(f"Y{i}", f"Yield {i} [c1].") for i in range(5)
    }
    c2_page = f"https://{PERMITTED}/drought"
    web = FakeWeb(
        pages={**c1_pages, c2_page: html("Drought", "Drought index fell [c2].")},
        results_by_term={"yields": list(c1_pages), "drought": [c2_page]},
    )
    model = ScriptedModel(
        handlers(planner=plan_queries(("crop yields", "en"), ("drought index", "en")))
    )

    outcome = await run(harness.brief(documents_per_round=3), harness.deps(model, web))

    assert c2_page in web.fetches
    assert outcome.criteria["c2"].status is CriterionStatus.ANSWERED


async def test_opposing_only_evidence_never_supports_an_affirmative_statement(harness):
    """M09, F06."""
    model = ScriptedModel(handlers(extractor=extract_each_passage("opposing")))

    outcome = await run(harness.brief(), harness.deps(model, two_page_web()))

    assert all(c.status is not CriterionStatus.ANSWERED for c in outcome.criteria.values())
    assert outcome.rejected_statements >= 1
    assert outcome.report is not ReportKind.NARRATIVE
    assert "Finding 0" not in outcome.report_markdown


async def test_known_original_urls_are_fetched_without_searching_for_them(harness):
    known = f"https://{PERMITTED}/programme"
    web = FakeWeb(pages={known: html("Programme", "Loans up to 50 million HUF [c1] [c2].")})
    model = ScriptedModel(handlers(planner=plan_nothing()))

    outcome = await run(replace(harness.brief(), known_urls=(known,)), harness.deps(model, web))

    assert web.fetches == [known]
    assert outcome.documents == 1
    assert "50 million HUF" in outcome.report_markdown
