"""Execution modes and run lifecycle (plan §4.1): what each mode may do, and resume."""

from __future__ import annotations

import uuid

import pytest
from pipeline_fakes import FakeWeb, ScriptedModel, SimulatedCrash, calls_by_role
from pipeline_harness import PHASE_3, ROLES, acquire_without_processing, handlers, two_page_web

from research_engine.pipeline.brief import Mode
from research_engine.pipeline.errors import ConfigError
from research_engine.pipeline.loop import run
from research_engine.pipeline.outcome import ReportKind, StopReason

pytestmark = PHASE_3

STAGE_ORDER = ROLES  # planner, extractor, verifier, assessor, writer


async def test_retained_only_processes_retained_work_without_acquisition(harness):
    await acquire_without_processing(harness)

    model, web = ScriptedModel(handlers()), FakeWeb()
    outcome = await run(harness.brief(mode=Mode.RETAINED_ONLY), harness.deps(model, web))

    assert outcome.mode is Mode.RETAINED_ONLY
    assert model.count("planner") == 0
    assert web.searches == [] and web.fetches == []
    assert all(model.count(r) >= 1 for r in ("extractor", "verifier", "assessor", "writer"))
    assert outcome.unprocessed_passages == 0
    assert outcome.report is ReportKind.NARRATIVE


async def test_synthesis_only_calls_the_writer_and_nothing_else(harness):
    await run(harness.brief(), harness.deps(ScriptedModel(handlers()), two_page_web()))

    model, web = ScriptedModel(handlers()), FakeWeb()
    outcome = await run(harness.brief(mode=Mode.SYNTHESIS_ONLY), harness.deps(model, web))

    # The corpus is unchanged, so the identical writer request reuses the stored
    # narrative (plan §5.1); no other role may run in this mode.
    assert set(calls_by_role(model)) <= {"writer"}
    assert web.searches == [] and web.fetches == []
    assert outcome.stop is StopReason.REPORT_ONLY
    assert outcome.report is ReportKind.NARRATIVE


async def test_synthesis_only_marks_criteria_stale_instead_of_reassessing(harness):
    """Verified evidence exists but was never assessed: report it, flag it, don't assess."""
    first = ScriptedModel(handlers(), crash_on=("assessor", 1))
    with pytest.raises(SimulatedCrash):
        await run(harness.brief(), harness.deps(first, two_page_web()))
    await harness.cancel_unfinished()

    model = ScriptedModel(handlers())
    outcome = await run(harness.brief(mode=Mode.SYNTHESIS_ONLY), harness.deps(model, FakeWeb()))

    assert model.count("assessor") == 0
    assert all(c.stale for c in outcome.criteria.values())
    assert "50 million HUF" in outcome.report_markdown
    assert outcome.report_markdown.count("| not assessed |") == 2


@pytest.mark.parametrize("crash_role", STAGE_ORDER)
async def test_resume_after_a_crash_repeats_no_completed_work(harness, crash_role):
    run_id = uuid.uuid4()
    first = ScriptedModel(handlers(), crash_on=(crash_role, 1))
    with pytest.raises(SimulatedCrash):
        await run(harness.brief(), harness.deps(first, two_page_web()), run_id=run_id)

    model, web = ScriptedModel(handlers()), two_page_web()
    outcome = await run(harness.brief(), harness.deps(model, web), run_id=run_id)

    completed = STAGE_ORDER[: STAGE_ORDER.index(crash_role)]
    assert all(model.count(role) == 0 for role in completed), calls_by_role(model)
    if crash_role != "planner":
        assert web.searches == []  # searches finished before the crash are not repeated
    assert outcome.run_id == run_id
    assert outcome.stop is StopReason.ANSWERED
    assert outcome.report is ReportKind.NARRATIVE


async def test_resume_with_a_changed_brief_is_refused(harness):
    run_id = uuid.uuid4()
    first = ScriptedModel(handlers(), crash_on=("writer", 1))
    with pytest.raises(SimulatedCrash):
        await run(harness.brief(), harness.deps(first, two_page_web()), run_id=run_id)

    model = ScriptedModel(handlers())
    with pytest.raises(ConfigError):
        await run(
            harness.brief(mode=Mode.RETAINED_ONLY), harness.deps(model, FakeWeb()), run_id=run_id
        )
    assert model.calls == []


async def test_resuming_a_finished_run_returns_its_outcome_without_dispatch(harness):
    run_id = uuid.uuid4()
    done = await run(
        harness.brief(), harness.deps(ScriptedModel(handlers()), two_page_web()), run_id=run_id
    )

    model, web = ScriptedModel(handlers()), FakeWeb()
    again = await run(harness.brief(), harness.deps(model, web), run_id=run_id)

    assert model.calls == [] and web.searches == []
    assert again == done
