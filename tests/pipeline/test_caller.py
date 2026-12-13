"""The generic caller against the real repository: admission on every attempt,
retries, one correction, identity reuse and settlement (plan §5.1, §5.2)."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import pytest
from pipeline_fakes import ScriptedModel, SimulatedCrash, http_error, invalid_json, plan_queries
from pipeline_harness import ROLES, Harness, profile
from sqlalchemy import select

from research_engine.db.models import AgentExecution, UsageRecord
from research_engine.pipeline.brief import Brief
from research_engine.pipeline.caller import Caller, Validation
from research_engine.pipeline.errors import (
    BudgetLimit,
    ConfigError,
    CountLimit,
    ModelOutputInvalid,
    ProviderUnavailable,
)
from research_engine.pipeline.ledger import Ledger
from research_engine.pipeline.repository import Repository, RunState
from research_engine.pipeline.schemas import ResearchPlan

pytestmark = pytest.mark.integration

REQUEST = {"criteria": [{"id": "c1", "text": "Loan terms"}], "refs": {}}


@dataclass
class Setup:
    caller: Caller
    repo: Repository
    run: RunState


async def open_caller(
    harness: Harness,
    model: ScriptedModel,
    *,
    brief: Brief | None = None,
    run_id: Any = None,
    prompt: str = "Plan searches.",
    **profile_overrides: Any,
) -> Setup:
    brief = brief or harness.brief()
    if run_id is None:
        await harness.cancel_unfinished()  # a new run follows the previous one
    else:
        await harness.expire_leases()  # resuming after the previous driver stopped
    repo = Repository(harness.database)
    run = await repo.open(brief, run_id)
    ledger = Ledger(brief.limits, totals=run.totals, active_seconds=run.active_seconds)
    profiles = {role: profile(**profile_overrides) for role in ROLES}
    prompts = {role: prompt for role in ROLES}
    caller = Caller(model, profiles, prompts, ledger, repo, run, policy_hash="policy")
    return Setup(caller, repo, run)


async def rows(harness: Harness, run: RunState) -> tuple[list[AgentExecution], list[UsageRecord]]:
    async with harness.database.transaction() as session:
        executions = (
            await session.scalars(
                select(AgentExecution)
                .where(AgentExecution.run_id == run.run_id)
                .order_by(AgentExecution.created_at)
            )
        ).all()
        usage = (
            await session.scalars(select(UsageRecord).where(UsageRecord.run_id == run.run_id))
        ).all()
    return list(executions), list(usage)


def english_only(plan: ResearchPlan) -> Validation:
    rejected = tuple(q.text for q in plan.queries if q.language != "en")
    return Validation(accepted=len(plan.queries) - len(rejected), rejected=rejected)


async def test_a_call_is_recorded_once_and_settled_from_reported_usage(harness):
    model = ScriptedModel({"planner": plan_queries(("loans", "en"))})
    setup = await open_caller(harness, model, price_per_million=1.0)

    result = await setup.caller.call("planner", REQUEST, ResearchPlan)

    assert result.value.queries[0].text == "loans" and result.dispatches == 1
    executions, usage = await rows(harness, setup.run)
    assert [e.status for e in executions] == ["completed"]
    assert [(u.cost_kind, u.cost) for u in usage] == [("reported", Decimal("0.001200"))]
    assert setup.caller.ledger.totals.spent == Decimal("0.001200")
    assert setup.caller.ledger.exposure == 0


async def test_a_completed_identity_is_reused_across_runs_of_the_project(harness, other_project):
    model = ScriptedModel({"planner": plan_queries(("loans", "en"))})
    first = await open_caller(harness, model)
    await first.caller.call("planner", REQUEST, ResearchPlan)

    second = await open_caller(harness, model)  # a new run in the same project
    reused = await second.caller.call("planner", REQUEST, ResearchPlan)
    assert reused.dispatches == 0 and model.count("planner") == 1

    elsewhere = await open_caller(harness, model, brief=harness.brief(project=other_project))
    await elsewhere.caller.call("planner", REQUEST, ResearchPlan)
    assert model.count("planner") == 2  # identity is project-scoped


async def test_identity_changes_with_prompt_settings_and_request(harness):
    model = ScriptedModel({"planner": plan_queries(("loans", "en"))})
    base = (await open_caller(harness, model)).caller.identity("planner", REQUEST, ResearchPlan)
    variants = [
        (await open_caller(harness, model, prompt="Other prompt")).caller,
        (await open_caller(harness, model, max_output_tokens=100)).caller,
        (await open_caller(harness, model, temperature=0.5)).caller,
    ]
    for caller in variants:
        assert caller.identity("planner", REQUEST, ResearchPlan) != base
    caller = variants[0]
    assert caller.identity("planner", {**REQUEST, "refs": {"P1": "passage"}}, ResearchPlan) != (
        caller.identity("planner", REQUEST, ResearchPlan)
    )


async def test_retryable_errors_are_separate_admitted_dispatches(harness):
    model = ScriptedModel(
        {"planner": [http_error(429), http_error(503), plan_queries(("a", "en"))]}
    )
    setup = await open_caller(harness, model)

    result = await setup.caller.call("planner", REQUEST, ResearchPlan)

    assert result.dispatches == 3
    executions, usage = await rows(harness, setup.run)
    assert [e.status for e in executions] == ["failed", "failed", "completed"]
    kinds = {(u.details.get("status"), u.cost_kind) for u in usage}
    # 429 was refused before processing; 503 may have been billed, so it is charged.
    assert (429, "reported") in kinds and (503, "estimated") in kinds
    assert setup.caller.ledger.totals.model_dispatches == 3


async def test_retries_exhausted_raise_provider_unavailable(harness):
    model = ScriptedModel({"planner": http_error(503)})
    setup = await open_caller(harness, model, retries=1)

    with pytest.raises(ProviderUnavailable):
        await setup.caller.call("planner", REQUEST, ResearchPlan)
    assert model.count("planner") == 2


async def test_a_non_retryable_error_is_not_retried(harness):
    model = ScriptedModel({"planner": http_error(400)})
    setup = await open_caller(harness, model)

    with pytest.raises(ProviderUnavailable):
        await setup.caller.call("planner", REQUEST, ResearchPlan)
    assert model.count("planner") == 1


async def test_a_retry_that_fails_admission_is_not_sent(harness):
    model = ScriptedModel({"planner": [http_error(429), plan_queries(("a", "en"))]})
    brief = harness.brief(max_model_dispatches=9, report_dispatches=8)
    setup = await open_caller(harness, model, brief=brief)

    with pytest.raises(CountLimit):
        await setup.caller.call("planner", REQUEST, ResearchPlan)
    assert model.count("planner") == 1


async def test_one_correction_for_an_unusable_reply(harness):
    model = ScriptedModel({"planner": [invalid_json(), plan_queries(("loans", "en"))]})
    setup = await open_caller(harness, model)

    result = await setup.caller.call("planner", REQUEST, ResearchPlan)

    assert result.dispatches == 2
    correction = model.calls[1][1]["correction"]
    assert correction["attempt"] == 1 and correction["rejected"]
    executions, _ = await rows(harness, setup.run)
    assert [e.output["usable"] for e in executions] == [False, True]


async def test_still_unusable_after_the_correction_raises(harness):
    model = ScriptedModel({"planner": invalid_json()})
    setup = await open_caller(harness, model)

    with pytest.raises(ModelOutputInvalid):
        await setup.caller.call("planner", REQUEST, ResearchPlan)
    assert model.count("planner") == 2


async def test_partial_acceptance_is_kept_without_correction(harness):
    model = ScriptedModel({"planner": plan_queries(("loans", "en"), ("hitel", "hu"))})
    setup = await open_caller(harness, model)

    result = await setup.caller.call("planner", REQUEST, ResearchPlan, english_only)

    assert model.count("planner") == 1
    assert result.validation == Validation(accepted=1, rejected=("hitel",))


async def test_zero_accepted_with_rejections_triggers_the_correction(harness):
    model = ScriptedModel({"planner": [plan_queries(("hitel", "hu")), plan_queries(("a", "en"))]})
    setup = await open_caller(harness, model)

    result = await setup.caller.call("planner", REQUEST, ResearchPlan, english_only)

    assert model.count("planner") == 2 and result.validation.accepted == 1
    assert model.calls[1][1]["correction"]["rejected"] == ["hitel"]


async def test_a_correction_that_fails_admission_is_not_sent(harness):
    model = ScriptedModel(
        {"writer": [invalid_json(), plan_queries(("a", "en"))]},
        tokens_by_role={"writer": [(1_000, 40_000)]},
    )
    brief = harness.brief(max_usd=Decimal("0.05"))
    setup = await open_caller(harness, model, brief=brief, price_per_million=1.0)

    with pytest.raises(BudgetLimit):
        await setup.caller.call("writer", REQUEST, ResearchPlan)
    assert model.count("writer") == 1


async def test_an_oversized_request_is_refused_before_dispatch(harness):
    model = ScriptedModel({"planner": plan_queries(("a", "en"))})
    setup = await open_caller(harness, model, max_context_chars=1_000)

    with pytest.raises(ConfigError):
        await setup.caller.call(
            "planner", {"criteria": [{"id": "c1", "text": "x" * 2_000}]}, ResearchPlan
        )
    assert model.calls == []


async def test_unknown_usage_is_charged_at_the_bound(harness):
    model = ScriptedModel({"planner": plan_queries(("a", "en"))}, output_tokens=None)
    setup = await open_caller(harness, model)

    await setup.caller.call("planner", REQUEST, ResearchPlan)

    _, usage = await rows(harness, setup.run)
    assert [u.cost_kind for u in usage] == ["estimated"]
    assert setup.caller.ledger.totals.charged == usage[0].cost > 0


async def test_an_interrupted_dispatch_is_charged_once_and_sent_again_if_admitted(harness):
    crashing = ScriptedModel({"planner": plan_queries(("a", "en"))}, crash_on=("planner", 1))
    first = await open_caller(harness, crashing)
    with pytest.raises(SimulatedCrash):
        await first.caller.call("planner", REQUEST, ResearchPlan)

    model = ScriptedModel({"planner": plan_queries(("a", "en"))})
    resumed = await open_caller(harness, model, run_id=first.run.run_id)
    charged = resumed.run.totals.charged
    assert charged > 0 and resumed.run.totals.model_dispatches == 1

    await resumed.caller.call("planner", REQUEST, ResearchPlan)
    assert model.count("planner") == 1

    again = await open_caller(harness, model, run_id=first.run.run_id)
    assert again.run.totals.charged == charged  # settled once, not on every resume
    executions, usage = await rows(harness, first.run)
    assert [e.status for e in executions] == ["interrupted", "completed"]
    assert len(usage) == 2


async def test_an_interrupted_dispatch_is_not_resent_when_its_charge_exhausts_admission(harness):
    brief = harness.brief(max_usd=Decimal("0.012"))  # research share $0.009: one bound
    crashing = ScriptedModel({"planner": plan_queries(("a", "en"))}, crash_on=("planner", 1))
    first = await open_caller(harness, crashing, brief=brief, price_per_million=1.0)
    with pytest.raises(SimulatedCrash):
        await first.caller.call("planner", REQUEST, ResearchPlan)

    model = ScriptedModel({"planner": plan_queries(("a", "en"))})
    resumed = await open_caller(
        harness, model, brief=brief, run_id=first.run.run_id, price_per_million=1.0
    )
    with pytest.raises(BudgetLimit):
        await resumed.caller.call("planner", REQUEST, ResearchPlan)
    assert model.calls == []
