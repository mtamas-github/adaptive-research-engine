"""Execution safety: no automatic superseding, one owner per execution, and an
investigation identity for every brief (simulated providers, disposable database)."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from pipeline_fakes import ScriptedModel, SimulatedCrash
from pipeline_harness import handlers, two_page_web
from sqlalchemy import func, select
from test_programme import CHILD_K, _parent_run, child_runs
from test_programme import brief as programme_brief
from test_programme import model as programme_model
from test_programme import web as programme_web

from research_engine.db.models import AgentExecution, ResearchRun, ResearchTask, UsageRecord
from research_engine.pipeline.brief import Brief, Criterion
from research_engine.pipeline.corpus import criterion_key
from research_engine.pipeline.errors import (
    ExecutionOwned,
    OwnershipLost,
    RunCancelled,
    RunRefused,
)
from research_engine.pipeline.investigations import cancel
from research_engine.pipeline.knowledge import Knowledge
from research_engine.pipeline.ledger import Bound, Kind
from research_engine.pipeline.loop import run
from research_engine.pipeline.repository import Dispatch, Receipt, Repository, dispatch_key

pytestmark = pytest.mark.integration


async def row(harness, run_id: uuid.UUID) -> ResearchRun:
    async with harness.database.transaction() as session:
        found = await session.get(ResearchRun, run_id)
        assert found is not None
        return found


async def unfinished(harness) -> list[uuid.UUID]:
    async with harness.database.transaction() as session:
        return list(
            await session.scalars(
                select(ResearchRun.id).where(
                    ResearchRun.project_id == harness.project.id,
                    ResearchRun.status.in_(("created", "running", "paused", "review")),
                )
            )
        )


def dispatch() -> Dispatch:
    return Dispatch(
        key=dispatch_key(Kind.MODEL),
        kind=Kind.MODEL,
        agent="planner",
        provider="fake",
        bound=Bound(Decimal("0.05"), 10.0),
    )


def receipt() -> Receipt:
    return Receipt("completed", Decimal("0.01"), True, 1.0, text="{}", usable=True)


# --------------------------------------------------------------------------- refusal


async def test_a_new_run_is_refused_while_another_is_unfinished(harness):
    first = await Repository(harness.database).open(harness.brief())

    with pytest.raises(RunRefused) as refused:
        await Repository(harness.database).open(harness.brief(max_rounds=2))

    assert str(first.run_id) in str(refused.value) and "(running)" in str(refused.value)
    assert (await row(harness, first.run_id)).status == "running"  # nothing superseded
    await harness.cancel_unfinished()  # a person cancels it explicitly
    second = await Repository(harness.database).open(harness.brief())
    assert await unfinished(harness) == [second.run_id]


async def test_concurrent_starts_admit_exactly_one(harness):
    repos = [Repository(harness.database) for _ in range(4)]

    results = await asyncio.gather(
        *(r.open(harness.brief()) for r in repos), return_exceptions=True
    )

    opened = [r for r in results if not isinstance(r, BaseException)]
    refused = [r for r in results if isinstance(r, BaseException)]
    assert len(opened) == 1 and len(refused) == 3
    assert all(isinstance(e, RunRefused) for e in refused), refused
    assert await unfinished(harness) == [opened[0].run_id]


async def test_the_uniqueness_violation_becomes_the_same_refusal(harness):
    """A writer outside the repository holds an unfinished run uncommitted: the
    open waits on the database index and is refused cleanly once it commits."""
    other = uuid.uuid4()
    async with harness.database.transaction() as session:
        session.add(
            ResearchRun(
                id=other,
                project_id=harness.project.id,
                status="running",
                config_hash="x",
                settings={},
                active_seconds=0.0,
            )
        )
        await session.flush()
        opening = asyncio.create_task(Repository(harness.database).open(harness.brief()))
        await asyncio.sleep(0.5)  # the open has checked and now waits on the index
        assert not opening.done()

    with pytest.raises(RunRefused) as refused:
        await opening
    assert str(other) in str(refused.value)


# --------------------------------------------------------------------------- ownership


async def test_a_second_resume_is_refused_while_the_lease_is_live(harness):
    first = await Repository(harness.database).open(harness.brief())

    results = await asyncio.gather(
        *(Repository(harness.database).open(harness.brief(), first.run_id) for _ in range(3)),
        return_exceptions=True,
    )

    assert all(isinstance(e, ExecutionOwned) for e in results), results
    assert (await row(harness, first.run_id)).owner == first.owner


async def test_concurrent_resumes_after_expiry_admit_exactly_one(harness):
    first = await Repository(harness.database).open(harness.brief())
    await harness.expire_leases()

    results = await asyncio.gather(
        *(Repository(harness.database).open(harness.brief(), first.run_id) for _ in range(3)),
        return_exceptions=True,
    )

    resumed = [r for r in results if not isinstance(r, BaseException)]
    assert len(resumed) == 1
    assert all(isinstance(e, ExecutionOwned) for e in results if isinstance(e, BaseException))
    assert (await row(harness, first.run_id)).owner == resumed[0].owner


async def test_the_heartbeat_renews_a_live_lease_but_never_revives_an_expired_one(harness):
    repo = Repository(harness.database)
    state = await repo.open(harness.brief())
    before = (await row(harness, state.run_id)).owner_expires_at
    await asyncio.sleep(0.05)

    assert await repo.renew() == 1
    renewed = (await row(harness, state.run_id)).owner_expires_at
    assert renewed is not None and before is not None and renewed > before

    await harness.expire_leases()
    assert await repo.renew() == 0
    with pytest.raises(OwnershipLost):  # expiry alone stops the driver
        await repo.begin(state, dispatch())


async def test_a_stale_owner_cannot_dispatch_save_settle_or_finish(harness):
    stale = Repository(harness.database)
    state = await stale.open(harness.brief())
    in_flight = dispatch()
    await stale.begin(state, in_flight)  # the call is out when the driver stalls
    await harness.expire_leases()

    successor = Repository(harness.database)
    taken = await successor.open(harness.brief(), state.run_id)

    # The ambiguous dispatch was charged once at its bound, never re-sent blindly.
    async with harness.database.transaction() as session:
        execution = await session.scalar(
            select(AgentExecution).where(AgentExecution.operation_key == in_flight.key)
        )
        charges = list(
            await session.scalars(
                select(UsageRecord.cost).where(UsageRecord.operation_key == in_flight.key)
            )
        )
    assert execution is not None and execution.status == "interrupted"
    assert charges == [Decimal("0.05")]

    # The stale driver's late receipt is kept but not charged again.
    await stale.settle(state, in_flight, receipt())
    async with harness.database.transaction() as session:
        assert (
            await session.scalar(
                select(func.count()).where(UsageRecord.operation_key == in_flight.key)
            )
        ) == 1
    for attempt in (
        stale.begin(state, dispatch()),
        stale.save_plan(state, {"gaps": []}),
        stale.save_round(state, 1, {"gaps": []}, 1.0),
        stale.save_research(state, {"stop": "answered"}, 1.0),
        stale.finish(state, "answered", {"stop": "answered"}, 1.0),
    ):
        with pytest.raises(OwnershipLost):
            await attempt
    current = await row(harness, state.run_id)
    assert (current.status, current.owner, current.wave) == ("running", taken.owner, 0)
    assert "plan" not in current.settings and "outcome" not in current.settings

    await successor.begin(taken, dispatch())  # the new owner carries on
    await successor.finish(taken, "answered", {"stop": "answered"}, 2.0)
    done = await row(harness, state.run_id)
    assert (done.status, done.owner) == ("completed", None)


async def test_a_driver_that_stops_releases_its_runs_for_immediate_resume(harness):
    run_id = uuid.uuid4()
    with pytest.raises(SimulatedCrash):
        crashing = ScriptedModel(handlers(), crash_on=("assessor", 1))
        await run(harness.brief(), harness.deps(crashing, two_page_web()), run_id=run_id)
    assert (await row(harness, run_id)).owner is None

    outcome = await run(
        harness.brief(), harness.deps(ScriptedModel(handlers()), two_page_web()), run_id=run_id
    )
    assert outcome.run_id == run_id and (await row(harness, run_id)).owner is None


# --------------------------------------------------------------------------- cancellation


async def test_cancelling_stops_the_owner_and_frees_the_project(harness):
    repo = Repository(harness.database)
    state = await repo.open(harness.brief())
    async with harness.database.transaction() as session:
        found = await session.get(ResearchRun, state.run_id, with_for_update=True)
        assert found is not None
        await cancel(session, found)

    cancelled = await row(harness, state.run_id)
    assert (cancelled.status, cancelled.owner) == ("cancelled", None)
    with pytest.raises(RunCancelled):
        await repo.begin(state, dispatch())
    await Repository(harness.database).open(harness.brief())  # nothing unfinished now


@pytest.mark.parametrize("live", [True, False])
async def test_a_child_is_recovered_only_through_its_programme_owner(harness, live):
    """A driver dies while the child runs (no release: its leases stay). While the
    lease is live neither the programme nor the child can be taken; once expired,
    resuming the programme takes the child over with it and finishes the same run."""
    b = programme_brief(harness, CHILD_K)
    scripted = programme_model()
    scripted.crash_on = ("planner", 1)  # authorised children run first: the child plans first
    dead = replace(harness.deps(scripted, programme_web()), owner="dead-driver")
    with pytest.raises(SimulatedCrash):
        await run(b, dead)
    parent = await _parent_run(harness, b)
    [child] = await child_runs(harness, parent.id)
    assert (parent.status, parent.owner) == ("waiting", "dead-driver")
    assert (child.status, child.owner) == ("running", "dead-driver")

    child_brief = await _child_brief(harness, b, parent)
    with pytest.raises(ExecutionOwned):  # never the child on its own
        await Repository(harness.database).open(child_brief, child.id)
    if live:
        with pytest.raises(ExecutionOwned):
            await run(b, harness.deps(programme_model(), programme_web()), run_id=parent.id)
        return
    await harness.expire_leases()
    await run(b, harness.deps(programme_model(), programme_web()), run_id=parent.id)

    [after] = await child_runs(harness, parent.id)
    assert (after.id, after.status, after.owner) == (child.id, "completed", None)
    finished = await row(harness, parent.id)
    assert (finished.status, finished.owner) == ("completed", None)
    async with harness.database.transaction() as session:
        estimated = await session.scalar(
            select(func.count()).where(
                UsageRecord.run_id == child.id, UsageRecord.cost_kind == "estimated"
            )
        )
    assert estimated == 1  # the dead driver's in-flight planner call, charged once


async def _child_brief(harness, b: Brief, parent: ResearchRun) -> Brief:
    from research_engine.pipeline.programme import Allocation, child_brief

    current = parent.settings["current_child"]
    async with harness.database.transaction() as session:
        task = await session.get(ResearchTask, uuid.UUID(current["task"]))
        assert task is not None
        return child_brief(b, task.provenance, Allocation.from_wire(current["allocation"]))


# --------------------------------------------------------------------------- investigations


def objective(harness, question: str, *criteria: str, **limits) -> Brief:
    return replace(harness.brief(criteria=criteria, max_rounds=1, **limits), question=question)


A_QUESTION = "What agricultural financing is available, and on what terms?"
B_QUESTION = "Which export subsidies apply to grain, and who administers them?"
A_CRITERIA = ("Fixture criterion 1", "Fixture criterion 2")
B_CRITERIA = ("Export subsidy rates for grain", "Administering agency")


async def execute(harness, b: Brief) -> uuid.UUID:
    outcome = await run(b, harness.deps(ScriptedModel(handlers()), two_page_web()))
    return outcome.run_id


async def investigation(harness, run_id: uuid.UUID) -> ResearchTask:
    async with harness.database.transaction() as session:
        found = await session.get(ResearchRun, run_id)
        assert found is not None
        task = await session.get(ResearchTask, uuid.UUID(found.settings["investigation_task"]))
        assert task is not None
        return task


async def previous(harness, b: Brief) -> dict:
    """The plan a new execution of ``b`` would continue (the run is then cancelled)."""
    repo = Repository(harness.database)
    state = await repo.open(b)
    plan = await repo.previous_plan(state)
    await harness.cancel_unfinished()
    return plan


async def test_a_then_b_then_a_continues_a_own_plan(harness):
    a1 = await execute(harness, objective(harness, A_QUESTION, *A_CRITERIA))
    b1 = await execute(harness, objective(harness, B_QUESTION, *B_CRITERIA))
    a_plan = (await row(harness, a1)).settings["plan"]
    b_plan = (await row(harness, b1)).settings["plan"]

    # Limits, budgets and rounds are not part of the objective.
    again = objective(harness, A_QUESTION, *A_CRITERIA, max_usd=Decimal("3"))
    again = replace(again, limits=replace(again.limits, max_rounds=2))
    assert await previous(harness, again) == a_plan
    a2 = await execute(harness, again)

    assert (await investigation(harness, a2)).id == (await investigation(harness, a1)).id
    assert (await investigation(harness, b1)).id != (await investigation(harness, a1)).id
    a_keys = {criterion_key(Criterion("x", t)) for t in A_CRITERIA}
    b_keys = {criterion_key(Criterion("x", t)) for t in B_CRITERIA}
    a2_plan = (await row(harness, a2)).settings["plan"]
    assert {g["key"] for g in a2_plan["gaps"]} <= a_keys
    assert {g["key"] for g in b_plan["gaps"]} <= b_keys
    assert not any(q.get("gap_ids") and q in b_plan["queries"] for q in a2_plan["queries"])


async def test_identical_criterion_labels_never_carry_between_investigations(harness):
    """Both briefs label their criteria c1 and c2; B's first execution starts with no
    plan, so none of A's gaps or queued work becomes B's c1 or c2."""
    await execute(harness, objective(harness, A_QUESTION, *A_CRITERIA))
    b = objective(harness, B_QUESTION, *B_CRITERIA)
    assert [c.criterion_id for c in b.criteria] == ["c1", "c2"]

    assert await previous(harness, b) == {"queries": []}
    b1 = await execute(harness, b)
    b_keys = {criterion_key(c) for c in b.criteria}
    assert {g["key"] for g in (await row(harness, b1)).settings["plan"]["gaps"]} <= b_keys


async def test_knowledge_is_reused_without_the_plan(harness):
    """B shares one criterion with A: A's verified assessment of it informs B, while
    B's plan stays its own."""
    await execute(harness, objective(harness, A_QUESTION, *A_CRITERIA))
    b = objective(harness, B_QUESTION, "Administering agency", A_CRITERIA[0])

    known = await Knowledge(harness.database).latest_assessment(b)
    assert known is not None and set(known.states) == {"c2"}  # the shared criterion only
    assert await previous(harness, b) == {"queries": []}


async def test_a_historical_plan_is_associated_only_by_an_exact_objective(harness):
    """Runs that predate investigation identities carry no task: one with exactly this
    question and these criteria continues; one with other criteria does not."""
    a = objective(harness, A_QUESTION, *A_CRITERIA)
    keys = {c.criterion_id: criterion_key(c) for c in a.criteria}
    exact, partial = {"gaps": [], "queries": [{"text": "exact"}]}, {"queries": [{"text": "x"}]}
    async with harness.database.transaction() as session:
        for plan, criteria, age in ((exact, keys, 2), (partial, {"c1": keys["c1"]}, 1)):
            session.add(
                ResearchRun(
                    project_id=harness.project.id,
                    status="completed",
                    config_hash="historical",
                    settings={"question": A_QUESTION, "criteria": criteria, "plan": plan},
                    active_seconds=0.0,
                    started_at=datetime(2026, 1, age, tzinfo=UTC),
                )
            )

    assert await previous(harness, a) == exact
    other = objective(harness, B_QUESTION, *A_CRITERIA)
    assert await previous(harness, other) == {"queries": []}
