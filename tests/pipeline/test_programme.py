"""P2: static child investigations inside a programme execution — admission and
allocation, durable transitions T1–T3, guards, takeover, isolation and
reintegration, checked against the stored rows (invariants I1–I10).

All providers are simulated; nothing here is evidence of live model behaviour."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from pipeline_fakes import (
    FakeWeb,
    ScriptedModel,
    SimulatedCrash,
    assess_from_evidence,
    extract_each_passage,
    gap_refs,
    html,
    open_gap,
    verify_all,
)
from pipeline_harness import PHASE_3, handlers
from pydantic import BaseModel
from sqlalchemy import func, select
from test_open_web_policy import open_web

from research_engine.agents.evidence import ExtractionChoices
from research_engine.db.models import Claim, Evidence, ResearchRun, ResearchTask, UsageRecord
from research_engine.db.session import Database
from research_engine.pipeline import programme as programme_module
from research_engine.pipeline.brief import Brief, ChildCriterion, ChildSpec, Limits, Programme
from research_engine.pipeline.errors import ConfigError, RunCancelled
from research_engine.pipeline.investigations import cancel, programme_key
from research_engine.pipeline.ledger import Ledger, Totals
from research_engine.pipeline.loop import run
from research_engine.pipeline.schemas import (
    GapReport,
    PlannedQuery,
    ResearchPlan,
    RoundAssessment,
)

INTEGRATION = PHASE_3[0]

COMMUNITY = "https://groups.example.org/rules"
POLICY = "https://ads.example.com/policy"
CREATORS = "https://creators.example.io/sponsorship"
REDESIGN = "https://creators.example.io/news"
FORUM = "https://forum.example.net/sponsors"
TERMS = {
    "c1": "community channels",
    "c2": "ad policies",
    "k1": "creator sponsorship",
    "j1": "forum sponsorship",
}


def web() -> FakeWeb:
    return FakeWeb(
        pages={
            COMMUNITY: html("Rules", "Group rules allow sponsored posts once a month [c1]."),
            POLICY: html("Policy", "Financial ads need certification [c2]."),
            CREATORS: html("Creators", "Creators accept sponsorships from $200 [k1]."),
            REDESIGN: html("News", "The site was redesigned in 2024 [k1]."),
            FORUM: html("Forum", "The forum sells sponsor badges for $50 [j1]."),
        },
        results_by_term={
            TERMS["c1"]: [COMMUNITY],
            TERMS["c2"]: [POLICY],
            TERMS["k1"]: [CREATORS, REDESIGN],
            TERMS["j1"]: [FORUM],
        },
    )


def _ids(request: dict[str, Any]) -> list[str]:
    return [c["id"] for c in request.get("criteria", [])]


def planner(request: dict[str, Any]) -> BaseModel:
    """One search per criterion researched here that has a gap to plan now."""
    return ResearchPlan(
        queries=[
            PlannedQuery(text=TERMS[i], language="en", criterion_ids=[i], gap_refs=refs)
            for i in request["researched_here"]
            if i in TERMS and (refs := gap_refs(request, i))
        ]
    )


def assessor(partial: tuple[str, ...] = ("c1",)):
    """Answered from evidence, except the programme criteria in ``partial``, which
    stay partial with a gap so the programme keeps going."""
    inner = assess_from_evidence()

    def handler(request: dict[str, Any]) -> BaseModel:
        handler.requests.append(request)  # type: ignore[attr-defined]
        value = inner(request)
        assert isinstance(value, RoundAssessment)
        rows = [
            r.model_copy(
                update={
                    "state": "partial",
                    "gaps": [
                        GapReport(
                            text="Named opportunities missing",
                            continues=open_gap(request, r.criterion_id),
                        )
                    ],
                }
            )
            if r.criterion_id in partial and r.state == "answered"
            else r
            for r in value.criteria
        ]
        return RoundAssessment(criteria=rows)

    handler.requests = []  # type: ignore[attr-defined]
    return handler


def reusing_extractor(reuse: str = "$200"):
    """Reuses offered verified claims whose text contains ``reuse`` (for every criterion
    of the request); leaves the others out; new claims for passages without an offer."""
    plain = extract_each_passage()

    def handler(request: dict[str, Any]) -> BaseModel:
        handler.requests.append(request)  # type: ignore[attr-defined]
        offered = request.get("verified_claims", [])
        covered = {c["passage"] for c in offered}
        rest = {**request, "passages": [p for p in request["passages"] if p["ref"] not in covered]}
        value = plain(rest)
        assert isinstance(value, ExtractionChoices)
        done = [
            {
                "passage_id": p["ref"],
                "languages": ["en"],
                "material": True,
                "status": "complete",
                "rationale": "offered claim considered",
            }
            for p in request["passages"]
            if p["ref"] in covered
        ]
        return ExtractionChoices.model_validate(
            {
                **value.model_dump(),
                "reused_claims": [
                    {"ref": c["ref"], "requirement_ids": _ids(request)}
                    for c in offered
                    if reuse in c["text"]
                ],
                "passages": [*value.model_dump()["passages"], *done],
            }
        )

    handler.requests = []  # type: ignore[attr-defined]
    return handler


def counting_verifier(seen: list[str]):
    inner = verify_all()

    def handler(request: dict[str, Any]) -> BaseModel:
        seen.extend(link["claim"] for link in request.get("links", []))
        return inner(request)

    return handler


def model(seen: list[str] | None = None, **overrides: Any) -> ScriptedModel:
    roles = {
        "planner": planner,
        "assessor": assessor(),
        "extractor": reusing_extractor(),
        "verifier": counting_verifier(seen if seen is not None else []),
    }
    return ScriptedModel(handlers(**{**roles, **overrides}))


CHILD_K = ChildSpec(
    "creators",
    "Which creators accept sponsorship, and on what terms?",
    (ChildCriterion("k1", "Creator sponsorship terms", ("c1",)),),
    max_usd=Decimal("0.4"),
)
CHILD_J = ChildSpec(
    "forums",
    "Which forums sell sponsorship, and on what terms?",
    (ChildCriterion("j1", "Forum sponsorship terms", ("c1",)),),
    max_usd=Decimal("0.4"),
)


def brief(harness, *children: ChildSpec, **limits: Any) -> Brief:
    base = harness.brief(
        criteria=("Community channels and their rules", "Advertising policies"),
        max_rounds=limits.pop("max_rounds", 2),
        **limits,
    )
    return replace(
        base,
        required_languages=("en",),
        source_policy=open_web(),
        programme=Programme(children=children),
    )


async def tasks(harness, b: Brief) -> tuple[ResearchTask, list[ResearchTask]]:
    async with harness.database.transaction() as session:
        top = await session.scalar(
            select(ResearchTask).where(ResearchTask.canonical_key == programme_key(b))
        )
        assert top is not None
        kids = list(
            await session.scalars(
                select(ResearchTask)
                .where(ResearchTask.parent_id == top.id)
                .order_by(ResearchTask.created_at)
            )
        )
        return top, kids


async def child_runs(harness, parent: uuid.UUID) -> list[ResearchRun]:
    async with harness.database.transaction() as session:
        return list(
            await session.scalars(
                select(ResearchRun).where(
                    ResearchRun.settings["programme_run"].astext == str(parent)
                )
            )
        )


async def spend(harness, run_ids: list[uuid.UUID]) -> Decimal:
    async with harness.database.transaction() as session:
        return Decimal(
            await session.scalar(
                select(func.coalesce(func.sum(UsageRecord.cost), 0)).where(
                    UsageRecord.run_id.in_(run_ids)
                )
            )
        )


# --------------------------------------------------------------------------- lifecycle


@INTEGRATION
async def test_two_children_contribute_to_one_criterion_and_run_once_each(harness):
    seen: list[str] = []
    b = brief(harness, CHILD_K, CHILD_J)
    outcome = await run(b, harness.deps(model(seen), web()))

    top, kids = await tasks(harness, b)
    runs = await child_runs(harness, outcome.run_id)
    assert len(runs) == 2 and all(r.status == "completed" for r in runs)
    assert top.status == "pending" and [k.status for k in kids] == ["pending", "pending"]
    for kid in kids:
        assert [bool(a["run_id"]) for a in kid.provenance["authorisations"]] == [True]
        assert len(kid.provenance["executions"]) == 1
        execution = kid.provenance["executions"][0]
        assert execution["programme_run"] == str(outcome.run_id)
        assert execution["coverage"] in {"sufficient", "partial", "exhausted"}
    async with harness.database.transaction() as session:
        parent = await session.get(ResearchRun, outcome.run_id)
        assert parent is not None and parent.status == "completed"
        assert "current_child" not in parent.settings
        assert len(parent.settings["children_done"]) == 2

    # I1, I3, I6: every usage row belongs to one of these runs; the programme's
    # spend is the sum of its own and its children's rows, within its ceiling.
    ids = [outcome.run_id, *(r.id for r in runs)]
    total = await spend(harness, ids)
    assert total == outcome.spend_usd + outcome.charged_exposure_usd
    assert total <= b.limits.max_usd
    # I5: each child stayed within its admitted allocation.
    for kid in kids:
        execution = kid.provenance["executions"][0]
        child_spend = await spend(harness, [uuid.UUID(execution["run_id"])])
        assert child_spend <= Decimal(execution["allocation"]["usd"])
    # I8: active time is recorded once per run and stays within the ceiling.
    assert (
        sum((r.active_seconds or 0.0) for r in [*runs]) + (parent.active_seconds or 0.0)
        <= b.limits.max_active_seconds
    )
    # Report dispatches are never lent: children got at most the research share left.
    for kid in kids:
        allocation = kid.provenance["executions"][0]["allocation"]
        assert (
            allocation["model_dispatches"]
            <= b.limits.max_model_dispatches
            - (b.limits.report_dispatches)
            - programme_module.REINTEGRATION_DISPATCHES
        )

    # A second execution runs no child: their authorisations are consumed.
    again = await run(b, harness.deps(model(), web()))
    assert await child_runs(harness, again.run_id) == []
    _, kids = await tasks(harness, b)
    assert all(len(k.provenance["executions"]) == 1 for k in kids)
    assert "authorised" not in again.dossier_markdown


@INTEGRATION
async def test_a_child_runs_at_most_once_per_execution(harness):
    b = brief(harness, CHILD_K, max_rounds=3)
    # Create the tasks, then give the child a second authorisation before running.
    await run(
        replace(b, programme=Programme(children=(replace(CHILD_K, max_usd=None),))),
        harness.deps(model(), web()),
    )
    _, kids = await tasks(harness, b)
    async with harness.database.transaction() as session:
        kid = await session.get(ResearchTask, kids[0].id)
        assert kid is not None
        kid.provenance = {
            **kid.provenance,
            "authorisations": [
                {"usd": "0.3", "source": "test", "at": "", "run_id": None},
                {"usd": "0.3", "source": "test", "at": "", "run_id": None},
            ],
        }
    outcome = await run(b, harness.deps(model(), web()))
    assert len(await child_runs(harness, outcome.run_id)) == 1
    _, kids = await tasks(harness, b)
    assert [bool(a["run_id"]) for a in kids[0].provenance["authorisations"]] == [True, False]


# --------------------------------------------------------------------------- takeover


@INTEGRATION
async def test_takeover_keeps_the_programme_out_of_the_childs_criterion(harness):
    takeover = replace(
        CHILD_K,
        criteria=(ChildCriterion("k1", "Creator sponsorship terms", ("c2",)),),
        takes_over=("c2",),
    )
    scripted = model()
    w = web()
    b = brief(harness, takeover)
    outcome = await run(b, harness.deps(scripted, w))

    plans = [r for role, r in scripted.calls if role == "planner"]
    programme_plans = [r for r in plans if "k1" not in _ids(r)]
    assert programme_plans and all(r["researched_here"] == ["c1"] for r in programme_plans)
    assert (TERMS["c2"], "en") not in w.searches  # nobody owns c2 but the child
    extractions = [r for role, r in scripted.calls if role == "extractor"]
    for request in extractions:
        texts = " ".join(p["text"] for p in request["passages"])
        if "$200" in texts and "k1" not in _ids(request):
            # The child's document reaches the programme only by reintegration.
            assert _ids(request) == ["c2"] and request.get("verified_claims")
    # The programme still assesses c2; its planner sees the child that owns it.
    assessed = [r for role, r in scripted.calls if role == "assessor" and "c1" in _ids(r)]
    assert all("c2" in _ids(r) for r in assessed)
    assert all(r.get("investigations") for r in programme_plans)
    assert "researched by the child investigation" in outcome.report_markdown


@INTEGRATION
async def test_a_programme_whose_criteria_are_all_taken_over_does_no_discovery(harness):
    everything = replace(
        CHILD_K,
        criteria=(ChildCriterion("k1", "Creator sponsorship terms", ("c1", "c2")),),
        takes_over=("c1", "c2"),
    )
    scripted, w = model(), web()
    outcome = await run(brief(harness, everything), harness.deps(scripted, w))
    plans = [r for role, r in scripted.calls if role == "planner"]
    assert all(r["researched_here"] in (["k1"], []) for r in plans)  # only the child searched
    searched = {q for q, _ in w.searches}
    assert TERMS["c1"] not in searched and TERMS["c2"] not in searched
    assert "What agricultural financing" not in " ".join(searched)  # programme question
    assert outcome.coverage != "sufficient"
    assert len(await child_runs(harness, outcome.run_id)) == 1


# --------------------------------------------------------------------------- reintegration


@INTEGRATION
async def test_reintegration_reuses_relevant_child_claims_without_verifying_them(harness):
    seen: list[str] = []
    b = brief(harness, CHILD_K)
    outcome = await run(b, harness.deps(model(seen), web()))

    async with harness.database.transaction() as session:
        reused = list(
            await session.scalars(select(Claim).where(Claim.provenance.has_key("reused_from")))
        )
        links = list(
            await session.scalars(
                select(Evidence).where(Evidence.provenance.has_key("reused_from"))
            )
        )
        originals = {
            e.id: e
            for e in await session.scalars(
                select(Evidence).where(
                    Evidence.id.in_([uuid.UUID(x.provenance["reused_from"]) for x in links])
                )
            )
        }
    assert [c.text for c in reused] == ["Claim: Creators accept sponsorships from $200 [k1]."]
    assert reused[0].provenance["criterion_keys"] != []
    for link in links:
        original = originals[uuid.UUID(link.provenance["reused_from"])]
        assert (link.passage_id, link.verification_status) == (original.passage_id, "verified")
    # The reused claim was verified once, by the child; the irrelevant one not copied.
    assert seen.count("Claim: Creators accept sponsorships from $200 [k1].") == 1
    assert not any("redesigned" in c.text for c in reused)
    assert "$200" in outcome.report_markdown

    # Idempotent: a second execution reintegrates nothing again.
    again = model()
    await run(b, harness.deps(again, web()))
    for role, request in again.calls:
        if role == "extractor":
            assert "$200" not in " ".join(p["text"] for p in request["passages"])


# --------------------------------------------------------------------------- recovery


async def _parent_run(harness, b: Brief) -> ResearchRun:
    top, _ = await tasks(harness, b)
    async with harness.database.transaction() as session:
        row = await session.get(ResearchRun, uuid.UUID(top.provenance["executions"][-1]["run_id"]))
        assert row is not None
        return row


class CrashAfter:
    """A database fake passed through ``Deps``: the process dies right after the first
    commit that leaves the stored state matching ``when`` (a crash between two
    durable transitions)."""

    def __init__(self, inner: Database, when: Callable[[Any], Awaitable[bool]]) -> None:
        self.inner, self.when, self.fired = inner, when, False

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[Any]:
        async with self.inner.transaction() as session:
            yield session
        if not self.fired:
            async with self.inner.transaction() as check:
                if await self.when(check):
                    self.fired = True
                    raise SimulatedCrash("process died after this commit")


async def admitted_not_opened(session: Any) -> bool:
    """After T1, before T2: a programme waits and its child run does not exist yet."""
    for parent in await session.scalars(select(ResearchRun).where(ResearchRun.status == "waiting")):
        child = await session.get(
            ResearchRun, uuid.UUID(parent.settings["current_child"]["run_id"])
        )
        if child is None:
            return True
    return False


async def child_done_not_closed(session: Any) -> bool:
    """After the child's report, before T3: the child run is completed, its
    programme still waits for it."""
    for parent in await session.scalars(select(ResearchRun).where(ResearchRun.status == "waiting")):
        child = await session.get(
            ResearchRun, uuid.UUID(parent.settings["current_child"]["run_id"])
        )
        if child is not None and child.status == "completed":
            return True
    return False


@INTEGRATION
async def test_crash_after_admission_resumes_the_saved_child(harness):
    b = brief(harness, CHILD_K)
    deps = harness.deps(model(), web())
    crashing = replace(deps, db=CrashAfter(harness.database, admitted_not_opened))
    with pytest.raises(SimulatedCrash):
        await run(b, crashing)
    parent = await _parent_run(harness, b)
    assert parent.status == "waiting" and parent.settings["current_child"]
    saved = parent.settings["current_child"]
    assert await child_runs(harness, parent.id) == []  # T2 never happened
    _, kids = await tasks(harness, b)
    assert kids[0].status == "running"
    assert kids[0].provenance["authorisations"][0]["run_id"] == saved["run_id"]

    # Only the authorised child may start while the programme waits.
    with pytest.raises(ConfigError, match="waiting"):
        await run(harness.brief(), harness.deps(model(), web()))

    await run(b, harness.deps(model(), web()), run_id=parent.id)
    runs = await child_runs(harness, parent.id)
    assert [str(r.id) for r in runs] == [saved["run_id"]]
    _, kids = await tasks(harness, b)
    assert len(kids[0].provenance["executions"]) == 1 and kids[0].status == "pending"


@INTEGRATION
async def test_crash_during_the_child_resumes_the_same_child_run(harness):
    b = brief(harness, CHILD_K)
    scripted = model()
    scripted.crash_on = ("planner", 1)  # authorised children run first: the child plans first
    with pytest.raises(SimulatedCrash):
        await run(b, harness.deps(scripted, web()))
    parent = await _parent_run(harness, b)
    runs = await child_runs(harness, parent.id)
    assert parent.status == "waiting" and len(runs) == 1 and runs[0].status == "running"

    outcome = await run(b, harness.deps(scripted, web()), run_id=parent.id)
    after = await child_runs(harness, parent.id)
    assert [r.id for r in after] == [runs[0].id] and after[0].status == "completed"
    _, kids = await tasks(harness, b)
    assert len(kids[0].provenance["executions"]) == 1
    assert await spend(harness, [parent.id, runs[0].id]) == (
        outcome.spend_usd + outcome.charged_exposure_usd
    )


@INTEGRATION
async def test_crash_before_closing_does_not_rerun_the_finished_child(harness):
    b = brief(harness, CHILD_K)
    scripted = model()
    crashing = replace(
        harness.deps(scripted, web()), db=CrashAfter(harness.database, child_done_not_closed)
    )
    with pytest.raises(SimulatedCrash):
        await run(b, crashing)
    parent = await _parent_run(harness, b)
    runs = await child_runs(harness, parent.id)
    assert runs[0].status == "completed" and parent.status == "waiting"

    resumed = model()
    await run(b, harness.deps(resumed, web()), run_id=parent.id)
    # The child's stored outcome was returned: no child request was sent again.
    assert not any("k1" in _ids(r) for _, r in resumed.calls)
    assert [r.id for r in await child_runs(harness, parent.id)] == [runs[0].id]
    _, kids = await tasks(harness, b)
    assert kids[0].status == "pending" and len(kids[0].provenance["executions"]) == 1


@INTEGRATION
async def test_cancelling_a_waiting_programme_cancels_its_child(harness):
    b = brief(harness, CHILD_K)
    scripted = model()
    scripted.crash_on = ("planner", 1)  # the child's planning
    with pytest.raises(SimulatedCrash):
        await run(b, harness.deps(scripted, web()))
    parent = await _parent_run(harness, b)
    async with harness.database.transaction() as session:
        row = await session.get(ResearchRun, parent.id)
        assert row is not None
        await cancel(session, row)
        row.status = "cancelled"
    child = (await child_runs(harness, parent.id))[0]
    assert child.status == "cancelled"
    top, kids = await tasks(harness, b)
    assert top.status == "pending" and kids[0].status == "pending"
    # The interrupted child planner call was charged once, at its bound.
    async with harness.database.transaction() as session:
        charged = await session.scalar(
            select(func.count()).where(
                UsageRecord.run_id == child.id, UsageRecord.cost_kind == "estimated"
            )
        )
    assert charged == 1
    # Nothing is waiting now, so other work may start.
    await run(harness.brief(max_rounds=1), harness.deps(ScriptedModel(handlers()), web()))


class CancelAfter(CrashAfter):
    """A database fake passed through ``Deps``: a person cancels the waiting
    programme right after the first commit that leaves the stored state matching
    ``when``; the driver carries on, as a live driver would."""

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[Any]:
        async with self.inner.transaction() as session:
            yield session
        if not self.fired:
            async with self.inner.transaction() as check:
                matched = await self.when(check)
            if matched:
                self.fired = True
                async with self.inner.transaction() as session:
                    parent = await session.scalar(
                        select(ResearchRun).where(ResearchRun.status == "waiting").with_for_update()
                    )
                    assert parent is not None
                    await cancel(session, parent)


async def _cancelled_parent(harness, b: Brief) -> ResearchRun:
    parent = await _parent_run(harness, b)
    assert (parent.status, parent.stop_reason) == ("cancelled", "human_cancelled")
    assert "outcome" not in parent.settings and "research" not in parent.settings
    return parent


@INTEGRATION
async def test_a_programme_cancelled_after_its_child_finished_stays_cancelled(harness):
    """Cancelled between the child's completion and the programme's settlement: the
    programme never runs again, and no further child is admitted."""
    b = brief(harness, CHILD_K, CHILD_J)
    scripted = model()
    cancelling = replace(
        harness.deps(scripted, web()), db=CancelAfter(harness.database, child_done_not_closed)
    )
    with pytest.raises(RunCancelled):
        await run(b, cancelling)
    parent = await _cancelled_parent(harness, b)
    runs = await child_runs(harness, parent.id)
    assert [r.status for r in runs] == ["completed"]  # the second child never started
    _, kids = await tasks(harness, b)
    done = [k for k in kids if k.provenance.get("executions")]
    assert len(done) == 1 and all(k.status != "running" for k in kids)
    unused = [k for k in kids if not k.provenance.get("executions")]
    assert all(a.get("run_id") is None for k in unused for a in k.provenance["authorisations"])


@INTEGRATION
async def test_a_child_admitted_by_a_programme_cancelled_before_it_opened_never_runs(harness):
    b = brief(harness, CHILD_K)
    scripted = model()
    cancelling = replace(
        harness.deps(scripted, web()), db=CancelAfter(harness.database, admitted_not_opened)
    )
    with pytest.raises(RunCancelled):
        await run(b, cancelling)
    parent = await _cancelled_parent(harness, b)
    assert await child_runs(harness, parent.id) == []
    async with harness.database.transaction() as session:
        opened = await session.scalar(
            select(func.count())
            .select_from(ResearchRun)
            .where(ResearchRun.project_id == harness.project.id, ResearchRun.id != parent.id)
        )
    assert opened == 0  # not opened as an ordinary run either
    assert not any("k1" in _ids(r) for _, r in scripted.calls)
    _, kids = await tasks(harness, b)
    assert kids[0].status == "pending"
    # Resuming the cancelled programme does not bring it back.
    with pytest.raises(ConfigError, match="without an outcome"):
        await run(b, harness.deps(model(), web()), run_id=parent.id)


# --------------------------------------------------------------------------- allocation


def _stage(limits: Limits, totals: Totals) -> Any:
    return SimpleNamespace(
        brief=SimpleNamespace(limits=limits), ledger=Ledger(limits, totals=totals)
    )


def _child(usd: str, **record: Any) -> programme_module.Child:
    return programme_module.Child(
        uuid.uuid4(),
        "pending",
        {"authorisations": [{"usd": usd, "run_id": None}], "question": "Q", **record},
    )


def test_allocation_never_lends_the_report_reserve_or_report_dispatches():
    limits = Limits(max_usd=Decimal("2"), max_active_seconds=600, max_model_dispatches=60)
    fresh = programme_module.allocate(_stage(limits, Totals()), _child("5"))
    assert fresh is not None
    assert fresh.usd <= (Decimal("2") * Decimal("0.75")) / Decimal("1.15")
    assert fresh.model_dispatches == 60 - 8 - 4
    assert fresh.report_dispatches < fresh.model_dispatches
    assert fresh.seconds <= 600 * 0.75 / 1.15
    small = programme_module.allocate(_stage(limits, Totals()), _child("0.3"))
    assert small is not None and small.usd == Decimal("0.3")
    used = Totals(spent=Decimal("1.45"), model_dispatches=10)
    assert programme_module.allocate(_stage(limits, used), _child("1")) is None  # < $0.05
    late = Totals(model_dispatches=40)
    assert programme_module.allocate(_stage(limits, late), _child("1")) is None  # < 10 calls
    rounds = programme_module.allocate(_stage(limits, Totals()), _child("1", max_rounds=1))
    assert rounds is not None and rounds.rounds == 1


@INTEGRATION
async def test_a_child_that_exhausts_its_allocation_stops_inside_it(harness):
    tight = replace(CHILD_K, max_usd=Decimal("0.06"))
    b = brief(harness, tight)
    outcome = await run(b, harness.deps(model(), web(), price=20.0))
    _, kids = await tasks(harness, b)
    if kids[0].provenance["executions"]:
        execution = kids[0].provenance["executions"][0]
        assert await spend(harness, [uuid.UUID(execution["run_id"])]) <= Decimal("0.06")
    total = await spend(
        harness, [outcome.run_id, *(r.id for r in await child_runs(harness, outcome.run_id))]
    )
    assert total <= b.limits.max_usd


# --------------------------------------------------------------------------- isolation


@INTEGRATION
async def test_unrelated_unverified_work_is_left_alone(harness):
    unrelated = ScriptedModel(handlers(), crash_on=("verifier", 1))
    with pytest.raises(SimulatedCrash):
        await run(harness.brief(max_rounds=1), harness.deps(unrelated, web_with_loans()))
    async with harness.database.transaction() as session:
        pending = set(
            await session.scalars(
                select(Evidence.id).where(Evidence.verification_status == "unverified")
            )
        )
    assert pending
    await harness.cancel_unfinished()
    await run(brief(harness, CHILD_K), harness.deps(model(), web()))
    async with harness.database.transaction() as session:
        still = set(
            await session.scalars(
                select(Evidence.id).where(
                    Evidence.id.in_(pending), Evidence.verification_status == "unverified"
                )
            )
        )
    assert still == pending  # neither the programme nor its child verified them


def web_with_loans() -> FakeWeb:
    from pipeline_harness import two_page_web

    return two_page_web()
