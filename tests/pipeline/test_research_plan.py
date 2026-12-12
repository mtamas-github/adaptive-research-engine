"""The research plan (Phases B–D): code-owned gaps, explicit planning, statuses and
the stop derived in code.

Regression cases for failures observed in live business research:

- material gaps left without any work or recorded disposition;
- the same research repeated;
- partial research reported as sufficient;
- an authorised child pre-empted by newly proposed work.

All providers are simulated; nothing here is evidence of live model behaviour."""

from __future__ import annotations

import uuid
from dataclasses import replace
from typing import Any

from pipeline_fakes import FakeWeb, ScriptedModel, gap_refs, html, open_gap
from pipeline_harness import PHASE_3, handlers
from pydantic import BaseModel
from sqlalchemy import select
from test_open_web_policy import open_web
from test_programme import CHILD_K, brief, model, planner, tasks, web
from test_proposals import proposal, proposing
from test_research_intelligence import BRIEF

from research_engine.db.models import ResearchRun
from research_engine.pipeline.brief import Programme
from research_engine.pipeline.discovery import Query
from research_engine.pipeline.knowledge import Assessment, EvidenceItem
from research_engine.pipeline.loop import run
from research_engine.pipeline.outcome import CriterionState, CriterionStatus, StopReason
from research_engine.pipeline.plan import due
from research_engine.pipeline.schemas import (
    CriterionAssessment,
    GapDisposition,
    GapDivision,
    GapReport,
    PlannedQuery,
    ResearchPlan,
    RoundAssessment,
)
from research_engine.pipeline.work import (
    MAX_ATTEMPTS,
    NOT_RESEARCHED,
    PLAN_ATTEMPTS,
    Context,
    Plan,
    ReportedGap,
    Status,
    classify,
    gap_id,
    limit_reached,
    observe,
    outstanding,
    seed,
    stop_reason,
)

INTEGRATION = PHASE_3[0]
BRIEF_IDS = ("c1", "c2", "c3")


def assessment(**states: CriterionStatus) -> Assessment:
    return Assessment(
        {cid: CriterionState(cid, status, "x") for cid, status in states.items()}, "sig"
    )


def seeded() -> Plan:
    plan = Plan()
    seed(plan, BRIEF, None)
    return plan


# --------------------------------------------------------------------------- gaps


def test_every_incomplete_criterion_has_a_gap_and_ids_are_stable():
    plan = seeded()
    assert sorted(g.criterion_id for g in plan.gaps.values()) == ["c1", "c2", "c3"]
    assert all(g.text == NOT_RESEARCHED for g in plan.gaps.values())
    again = Plan.from_wire(plan.wire())
    seed(again, BRIEF, None)  # idempotent
    assert set(again.gaps) == set(plan.gaps)
    key = next(iter(plan.gaps.values())).key
    assert gap_id(key, "Fees  are MISSING") == gap_id(key, "fees are missing")


def test_an_incomplete_criterion_never_loses_its_last_gap():
    """The assessor reports a criterion partial but names no gap: code keeps one."""
    plan = seeded()
    observe(plan, BRIEF, assessment(c1=CriterionStatus.PARTIAL), [], [])
    assert [g.criterion_id for g in plan.gaps.values()].count("c1") == 1


def test_gaps_are_restated_resolved_and_opened_by_reference():
    plan = seeded()
    first = next(g for g in plan.gaps.values() if g.criterion_id == "c1")
    reported = [
        ReportedGap("c1", "Fees are not established", continues=first.id),
        ReportedGap("c1", "Contact routes are missing"),
    ]
    observe(plan, BRIEF, assessment(c1=CriterionStatus.PARTIAL), reported, [])
    texts = sorted(g.text for g in plan.of("c1"))
    assert texts == ["Contact routes are missing", "Fees are not established"]
    assert first.id in plan.gaps  # restated: same identity, its history kept
    observe(plan, BRIEF, assessment(c1=CriterionStatus.ANSWERED), [], [])
    assert plan.of("c1") == []  # answered: every gap resolved


def test_pending_work_for_one_gap_never_blocks_planning_another():
    plan = seeded()
    c1, c2 = (next(g.id for g in plan.gaps.values() if g.criterion_id == c) for c in ("c1", "c2"))
    plan.queries.append(Query("fees", "en", ("c1",), gap_ids=(c1,)))
    statuses = classify(plan, Context(runnable=frozenset({c1})))
    assert statuses[c1] is Status.PENDING and statuses[c2] is Status.NEEDS_PLANNING
    assert c2 in due(statuses) and c1 not in due(statuses)
    assert stop_reason(statuses, all_answered=False) is None  # research continues


# --------------------------------------------------------------------------- stopping


def test_no_further_value_exhaustion_blocking_and_human_input_are_never_sufficient():
    plan = seeded()
    ids = {g.criterion_id: g.id for g in plan.gaps.values()}
    plan.gaps[ids["c1"]].attempts = 1
    plan.gaps[ids["c2"]].disposition = "needs_human_input"
    plan.gaps[ids["c3"]].disposition = "blocked"
    statuses = classify(plan, Context(search_values={"c1": "none"}))
    assert statuses == {
        ids["c1"]: Status.EXHAUSTED,
        ids["c2"]: Status.AWAITING_INPUT,
        ids["c3"]: Status.BLOCKED,
    }
    assert stop_reason(statuses, all_answered=False) is StopReason.AWAITING_INPUT
    del statuses[ids["c2"]]
    assert stop_reason(statuses, all_answered=False) is StopReason.BLOCKED
    del statuses[ids["c3"]]
    assert stop_reason(statuses, all_answered=False) is StopReason.EXHAUSTED
    assert stop_reason({}, all_answered=True) is StopReason.SUFFICIENT


def test_repeated_planning_without_progress_exhausts_a_gap_with_a_recorded_reason():
    plan = seeded()
    gap = next(iter(plan.gaps.values()))
    gap.attempts = PLAN_ATTEMPTS
    statuses = classify(plan, Context())
    assert statuses[gap.id] is Status.EXHAUSTED
    limit_reached(plan, statuses)
    assert gap.disposition == "planning_limit" and "no progress" in gap.reason
    rows = outstanding(plan, statuses, BRIEF)
    assert any(row[1] == gap.text and row[2] == "exhausted" for row in rows)
    # A new execution may try once more; the unsuccessful plannings are kept.
    again = Plan.from_wire(plan.wire(), new_execution=True)
    kept = again.gaps[gap.id]
    assert kept.disposition == "" and kept.attempts == PLAN_ATTEMPTS
    assert classify(again, Context())[gap.id] is Status.NEEDS_PLANNING
    kept.attempts += 1
    assert classify(again, Context())[gap.id] is Status.EXHAUSTED
    # The bound holds in all executions together.
    kept.attempts = MAX_ATTEMPTS
    limit_reached(again, classify(again, Context()))
    final = Plan.from_wire(again.wire(), new_execution=True).gaps[gap.id]
    assert final.disposition == "planning_limit" and "in all executions" in final.reason


def test_without_a_way_to_plan_gaps_are_deferred_not_sufficient():
    plan = seeded()
    statuses = classify(plan, Context(can_plan=False))
    assert set(statuses.values()) == {Status.DEFERRED}
    assert stop_reason(statuses, all_answered=False) is StopReason.DEFERRED


# --------------------------------------------------------------------------- integrated


def partial_assessor(request: dict[str, Any]) -> BaseModel:
    """Every criterion partial with evidence, one continued gap each; value high."""
    rows = []
    for criterion in request["criteria"]:
        cid = criterion["id"]
        refs = [e["ref"] for e in request.get("evidence", []) if cid in e["criterion_ids"]]
        rows.append(
            CriterionAssessment(
                criterion_id=cid,
                state="partial" if refs else "unanswered",
                answer="fixture",
                evidence_refs=refs,
                gaps=[GapReport(text=f"{cid} detail missing", continues=open_gap(request, cid))],
            )
        )
    return RoundAssessment(criteria=rows)


def first_gap_only(requests: list[dict[str, Any]]):
    """Plans the first gap to plan now and ignores the others, even when corrected."""

    def handler(request: dict[str, Any]) -> BaseModel:
        requests.append(request)
        now = [g for g in request["gaps"] if g["plan_now"]]
        if not now or request.get("correction"):
            return ResearchPlan()
        gap = now[0]
        return ResearchPlan(
            queries=[
                PlannedQuery(
                    text=f"{gap['criterion_id']} search {len(requests)}",
                    language="en",
                    criterion_ids=[gap["criterion_id"]],
                    gap_refs=[gap["ref"]],
                )
            ]
        )

    return handler


@INTEGRATION
async def test_gaps_the_planner_ignores_get_one_correction_then_a_recorded_limitation(harness):
    """Observed: an assessment left partial criteria with no work, and the run ended.
    Now every gap to plan gets work, or one correction, then a recorded limitation."""
    requests: list[dict[str, Any]] = []
    b = replace(harness.brief(max_rounds=2), required_languages=("en",))
    model_ = ScriptedModel(handlers(planner=first_gap_only(requests), assessor=partial_assessor))
    outcome = await run(b, harness.deps(model_, FakeWeb()))

    first, correction = requests[0], requests[1]
    assert len([g for g in first["gaps"] if g["plan_now"]]) == 2
    assert len(correction["correction"]["missing_gaps"]) == 1
    assert "left without work (planning limitation)" in outcome.dossier_markdown
    assert "## Outstanding research" in outcome.report_markdown
    assert outcome.stop is not StopReason.SUFFICIENT
    async with harness.database.transaction() as session:
        row = await session.get(ResearchRun, outcome.run_id)
        assert row is not None
        saved = row.settings["plan"]
    # The ignored gap carries its recorded limitation; every open gap is reported
    # with its status, none silently dropped.
    c2 = [g for g in saved["gaps"].values() if g["criterion_id"] == "c2"]
    assert c2 and all(g["disposition"] == "planning_limit" for g in c2)
    table = outcome.report_markdown.split("## Outstanding research")[1]
    rows = [line for line in table.splitlines() if line.startswith("| ") and "---" not in line]
    assert len(rows) - 1 == len(saved["gaps"])  # header + one row per gap


@INTEGRATION
async def test_identical_and_cooled_searches_are_never_dispatched_again(harness):
    """Observed: the same site-restricted searches were repeated round after round."""
    page = "https://ads.example.com/policy"
    web_ = FakeWeb(pages={page: html("Policy", "Unrelated text.")}, results_by_term={"ad": [page]})

    def same_every_time(request: dict[str, Any]) -> BaseModel:
        return ResearchPlan(
            queries=[
                PlannedQuery(
                    text=f"site:ads.example.com ad policy {w}",
                    language="en",
                    criterion_ids=[g["criterion_id"]],
                    gap_refs=[g["ref"]],
                )
                for g in request["gaps"]
                if g["plan_now"] and g["criterion_id"] == "c1"
                for w in ("rules", "rules", "terms", "wording")
            ]
            + [
                PlannedQuery(
                    text="broad search",
                    language="en",
                    criterion_ids=[g["criterion_id"]],
                    gap_refs=[g["ref"]],
                )
                for g in request["gaps"]
                if g["plan_now"] and g["criterion_id"] != "c1"
            ]
        )

    b = replace(harness.brief(max_rounds=6, queries_per_round=4), required_languages=("en",))
    model_ = ScriptedModel(handlers(planner=same_every_time, assessor=partial_assessor))
    outcome = await run(b, harness.deps(model_, web_))
    assert len(web_.searches) == len(set(web_.searches))  # nothing identical twice
    site = [t for t, _ in web_.searches if t.startswith("site:")]
    assert len(site) <= 3  # one per round per site, then cooled and exhausted
    assert outcome.stop in {StopReason.EXHAUSTED, StopReason.MAX_ROUNDS}
    assert outcome.stop is not StopReason.SUFFICIENT


@INTEGRATION
async def test_a_carried_search_of_an_unproductive_approach_is_planned_again_not_resumed(harness):
    """Observed: searches queued in one execution for an approach that had failed
    (robots-refused site searches) ran unseen in the next, whose approach states
    start afresh. A carried search is held to its approach's state right after it was
    last tried; its gap is planned again with that history in view."""

    def site_searches(request: dict[str, Any]) -> BaseModel:
        return ResearchPlan(
            queries=[
                PlannedQuery(
                    text=(
                        f"site:ads.example.com c1 ad {w}"
                        if g["criterion_id"] == "c1"
                        else f"{g['criterion_id']} survey {w}"
                    ),
                    language="en",
                    criterion_ids=[g["criterion_id"]],
                    gap_refs=[g["ref"]],
                )
                for g in request["gaps"]
                if g["plan_now"]
                for w in ("rules", "terms")
            ]
        )

    b = replace(
        harness.brief(max_rounds=2, queries_per_round=4),
        required_languages=("en",),
        source_policy=open_web(),
    )
    web1 = FakeWeb(pages={})  # the site searches find nothing usable
    m1 = ScriptedModel(handlers(planner=site_searches, assessor=partial_assessor))
    first = await run(b, harness.deps(m1, web1))
    sent = [t for t, _ in web1.searches if t.startswith("site:")]
    assert sent == ["site:ads.example.com c1 ad rules", "site:ads.example.com c1 ad terms"]
    # A later planning queued one more search of that approach (as a planner may once
    # its cooling lapsed): the earlier execution's plan carries it.
    async with harness.database.transaction() as session:
        saved = await session.get(ResearchRun, first.run_id)
        assert saved is not None
        gaps = {g["criterion_id"]: i for i, g in saved.settings["plan"]["gaps"].items()}
        plan = {
            **saved.settings["plan"],
            "queries": [  # c2's gap never searched the site; the site itself had cooled
                {
                    "text": f"site:ads.example.com {c} ad wording",
                    "language": "en",
                    "criterion_ids": [c],
                    "gap_ids": [gaps[c]],
                }
                for c in ("c1", "c2")
            ],
        }
        saved.settings = {**saved.settings, "plan": plan}

    requests: list[dict[str, Any]] = []

    def broad(request: dict[str, Any]) -> BaseModel:
        requests.append(request)
        return ResearchPlan(
            queries=[
                PlannedQuery(
                    text=f"{g['criterion_id']} official register",
                    language="en",
                    criterion_ids=[g["criterion_id"]],
                    gap_refs=[g["ref"]],
                )
                for g in request["gaps"]
                if g["plan_now"]
            ]
        )

    web2 = FakeWeb(pages={})
    second = await run(
        replace(b, limits=replace(b.limits, max_rounds=1)),
        harness.deps(ScriptedModel(handlers(planner=broad, assessor=partial_assessor)), web2),
    )
    assert not [t for t, _ in web2.searches if t.startswith("site:")]
    assert ("c1 official register", "en") in web2.searches  # its gap was planned again
    c1 = next(g for g in requests[0]["gaps"] if g["criterion_id"] == "c1")
    assert c1["plan_now"]
    site = next(a for a in c1["approaches"] if a["kind"] == "site:ads.example.com")
    assert site["state"] == "active" and site["earlier_state"] == "cooling"
    assert "2 queued search(es) held back" in second.dossier_markdown


@INTEGRATION
async def test_partial_research_with_no_further_value_is_reported_exhausted(harness):
    """Observed: partial coverage with further_search_value none was called sufficient."""

    def none_assessor(request: dict[str, Any]) -> BaseModel:
        value = partial_assessor(request)
        assert isinstance(value, RoundAssessment)
        return RoundAssessment(
            criteria=[
                r.model_copy(
                    update={
                        "further_search_value": "none",
                        "further_search_reason": "not publicly documented",
                    }
                )
                for r in value.criteria
            ]
        )

    def one_search(request: dict[str, Any]) -> BaseModel:
        return ResearchPlan(
            queries=[
                PlannedQuery(
                    text=f"{g['criterion_id']} {g['ref']}",
                    language="en",
                    criterion_ids=[g["criterion_id"]],
                    gap_refs=[g["ref"]],
                )
                for g in request["gaps"]
                if g["plan_now"]
            ]
        )

    page = "https://a.example/x"
    web_ = FakeWeb(pages={page: html("A", "Fact [c1] [c2].")}, results_by_language={"en": [page]})
    b = replace(harness.brief(max_rounds=4), required_languages=("en",))
    model_ = ScriptedModel(handlers(planner=one_search, assessor=none_assessor))
    outcome = await run(b, harness.deps(model_, web_))
    assert outcome.stop is StopReason.EXHAUSTED
    assert all(c.status is not CriterionStatus.ANSWERED for c in outcome.criteria.values())
    table = outcome.report_markdown.split("## Outstanding research")[1]
    assert table.count("| exhausted |") == 2


@INTEGRATION
async def test_a_gap_needing_human_input_stops_awaiting_input(harness):
    def human(request: dict[str, Any]) -> BaseModel:
        return RoundAssessment(
            criteria=[
                CriterionAssessment(
                    criterion_id=c["id"],
                    state="unanswered",
                    answer="Only the organisation knows its own budget",
                    evidence_refs=[],
                    gaps=[
                        GapReport(
                            text="Internal budget",
                            continues=open_gap(request, c["id"]),
                            needs_human_input=True,
                        )
                    ],
                )
                for c in request["criteria"]
            ]
        )

    def plan_once(request: dict[str, Any]) -> BaseModel:
        return ResearchPlan(
            queries=[
                PlannedQuery(
                    text=f"budget {g['ref']}",
                    language="en",
                    criterion_ids=[g["criterion_id"]],
                    gap_refs=[g["ref"]],
                )
                for g in request["gaps"]
                if g["plan_now"]
            ]
        )

    b = replace(harness.brief(max_rounds=4), required_languages=("en",))
    model_ = ScriptedModel(handlers(planner=plan_once, assessor=human))
    outcome = await run(b, harness.deps(model_, FakeWeb()))
    assert outcome.stop is StopReason.AWAITING_INPUT
    assert model_.count("planner") == 1  # never planned again once a person must answer
    assert "awaiting input" in outcome.report_markdown


@INTEGRATION
async def test_an_authorised_child_runs_before_newly_proposed_work(harness):
    """Observed: proposals ended the execution before the authorised child could run.
    Now authorised children run first; proposals wait for a person afterwards."""
    b = brief(harness, CHILD_K, max_rounds=2)
    b = replace(
        b, programme=Programme(children=(CHILD_K,), decomposition="propose", max_proposals=2)
    )
    forums = proposal(
        question="Which forums sell sponsor badges?",
        criteria=(("p1", "Forum sponsorship terms", ("c1",)),),
    )
    scripted = model(planner=proposing(forums))
    outcome = await run(b, harness.deps(scripted, web()))

    async with harness.database.transaction() as session:
        children = list(
            await session.scalars(
                select(ResearchRun).where(
                    ResearchRun.settings["programme_run"].astext == str(outcome.run_id)
                )
            )
        )
    _, kids = await tasks(harness, b)
    authorised = next(k for k in kids if k.text == CHILD_K.question)
    assert [r.settings["investigation_task"] for r in children] == [str(authorised.id)]
    assert children[0].status == "completed"
    # The child planned and searched before the programme planned or proposed.
    calls = [(role, [c["id"] for c in r.get("criteria", [])]) for role, r in scripted.calls]
    first_programme = next(i for i, (role, ids) in enumerate(calls) if "c1" in ids)
    assert any(role == "planner" and ids == ["k1"] for role, ids in calls[:first_programme])
    # The proposal was recorded for a person; it started nothing.
    proposed = [k for k in kids if k.text != CHILD_K.question]
    top, _ = await tasks(harness, b)
    assert len(proposed) == 1, (
        top.provenance.get("rejected_proposals") and proposed[0].status == "blocked"
    )
    assert outcome.blocked_reason == "proposal"
    assert outcome.spend_usd <= b.limits.max_usd


@INTEGRATION
async def test_a_programme_continues_its_plan_in_the_next_execution(harness):
    """Unfinished work stays visible: the next execution starts from the saved plan
    (its gaps and queued searches), not from the question alone."""
    b = brief(harness, max_rounds=1, queries_per_round=1)
    first_requests: list[dict[str, Any]] = []

    def two_searches(request: dict[str, Any]) -> BaseModel:
        first_requests.append(request)
        refs = gap_refs(request, "c1")
        return ResearchPlan(
            queries=[
                PlannedQuery(text=t, language="en", criterion_ids=["c1"], gap_refs=refs)
                for t in ("community channels", "community rules archive")
            ]
            if refs
            else []
        )

    await run(b, harness.deps(model(planner=two_searches), web()))
    second = model(planner=planner)
    w = web()
    await run(brief(harness, max_rounds=3, queries_per_round=1), harness.deps(second, w))
    assert ("community rules archive", "en") in w.searches  # the queued search ran
    assert ("community channels", "en") not in w.searches  # the sent one did not
    # c1 had queued work, so the next execution's first planning did not plan it.
    first_plan = next(r for role, r in second.calls if role == "planner")
    assert not any(g["criterion_id"] == "c1" and g["plan_now"] for g in first_plan["gaps"])


def test_childrens_research_is_bounded_oldest_searches_first():
    from research_engine.pipeline.caller import canonical
    from research_engine.pipeline.plan import _children

    def child(n: int, searches: int) -> dict[str, Any]:
        return {
            "ref": f"I{n}",
            "task": "t",
            "research": {
                "searched": [f"child {n} search {i} [en]: nothing new" for i in range(searches)],
                "criteria": [{"criterion": 1, "state": "partial", "established": "y"}],
            },
        }

    rows = _children((child(1, 40), child(2, 5), {"ref": "I3", "task": "t"}), 1_000)
    assert rows[2] is None  # it has not run
    first, second = rows[0], rows[1]
    assert first is not None and second is not None
    assert len(canonical(first)) <= 500 and len(canonical(second)) <= 500  # equal shares
    assert first["searched"][0] == "child 1 search 0 [en]: nothing new"  # newest kept
    assert first["searches_omitted"] == 40 - len(first["searched"])
    assert len(second["searched"]) == 5 and "searches_omitted" not in second


def test_a_childs_outcomes_outlast_its_older_searches():
    from research_engine.pipeline.caller import canonical
    from research_engine.pipeline.programme import CHILD_MIN_SEARCHES, trim_research

    research = {
        "searched": [f"search {i} [en]: 1 new documents" for i in range(30)],
        "criteria": [
            {
                "criterion": n,
                "state": "partial",
                "established": "e" * 200,
                "not_established": [f"gap {n}.{k} " + "g" * 100 for k in range(3)],
            }
            for n in (1, 2)
        ],
    }
    trimmed = trim_research(research, 1_200)
    assert len(canonical(trimmed)) <= 1_200
    # Older searches go first, then what it could not establish; the newest
    # searches and every criterion's state and answer stay.
    assert trimmed["searched"] == research["searched"][:CHILD_MIN_SEARCHES]
    assert trimmed["searches_omitted"] == 30 - CHILD_MIN_SEARCHES
    assert trimmed["not_established_omitted"] >= 1
    assert [c["established"] for c in trimmed["criteria"]] == ["e" * 200] * 2
    # Only when the outcomes alone do not fit are the newest searches dropped too.
    outcomes = [
        {k: v for k, v in c.items() if k != "not_established"} for c in research["criteria"]
    ]
    bare = {"searched": [], "criteria": outcomes, "searches_omitted": 30}
    tight = trim_research(research, len(canonical(bare)) + 60)
    assert not tight["searched"] and tight["searches_omitted"] == 30
    assert all(not c["not_established"] for c in tight["criteria"])
    assert research["searched"][0] == "search 0 [en]: 1 new documents"  # input unchanged


# --------------------------------------------------------------------------- gap progress


def _evidence(n: int, document: uuid.UUID, criterion: str = "c1") -> EvidenceItem:
    return EvidenceItem(
        uuid.UUID(int=n), f"claim {n}", "supports", (criterion,), document, "u", "t"
    )


def test_evidence_from_one_gaps_work_never_resets_another_gaps_attempts():
    """Phase E: a document found for one gap reset every gap of the criterion, so a
    gap that never progressed was planned again and again."""
    plan = Plan()
    observe(
        plan,
        BRIEF,
        assessment(c1="partial"),
        [ReportedGap("c1", "prices"), ReportedGap("c1", "terms")],
        [],
    )
    prices, terms = (
        next(g for g in plan.gaps.values() if g.text == t) for t in ("prices", "terms")
    )
    prices.attempts = terms.attempts = 2
    document = uuid.uuid4()
    prices.documents.append(str(document))
    item = _evidence(1, document)
    cited = Assessment(
        {
            "c1": CriterionState(
                "c1", CriterionStatus.PARTIAL, "x", evidence_ids=(item.evidence_id,)
            )
        },
        "sig",
    )
    reported = [ReportedGap("c1", "prices", prices.id), ReportedGap("c1", "terms", terms.id)]
    observe(plan, BRIEF, cited, reported, [item])
    assert (prices.attempts, prices.evidence, prices.cited) == (0, 1, 1)
    assert (terms.attempts, terms.evidence, terms.cited) == (2, 0, 0)
    # Evidence the assessor does not use is not meaningful progress.
    prices.attempts = 2
    other = _evidence(2, document)
    observe(plan, BRIEF, cited, reported, [item, other])
    assert (prices.attempts, prices.evidence, prices.cited) == (2, 2, 1)


def test_queued_work_does_not_keep_an_exhausted_gap_open():
    plan = seeded()
    gap = next(iter(plan.gaps.values()))
    other = next(g for g in plan.gaps.values() if g.id != gap.id)
    plan.queries = [
        Query("mine", "en", ("c1",), (gap.id,)),
        Query("shared", "en", ("c1",), (gap.id, other.id)),
        Query("carried", "en", ("c1",)),
    ]
    plan.links = {"https://x.example/a": [gap.id], "https://x.example/b": [gap.id, other.id]}
    gap.attempts = PLAN_ATTEMPTS
    runnable = Context(runnable=frozenset({gap.id, other.id}))
    statuses = classify(plan, runnable)
    assert statuses[gap.id] is Status.EXHAUSTED and statuses[other.id] is Status.PENDING
    # Only a link left serving no gap is released; a shared one stays queued.
    assert limit_reached(plan, statuses) == ["https://x.example/a"]
    assert [(q.text, q.gap_ids) for q in plan.queries] == [
        ("shared", (other.id,)),
        ("carried", ()),
    ]
    assert plan.links == {"https://x.example/b": [other.id]}
    # Work that already ran is assessed before the gap is judged.
    gap.disposition, gap.worked = "", True
    assert classify(plan, runnable)[gap.id] is Status.PENDING


def test_queued_work_for_a_resolved_or_closed_gap_is_dropped():
    """Queued work is revalidated against the gaps it serves: a gap resolved by the
    assessment or given a disposition no longer runs it; other gaps keep theirs."""
    plan = seeded()
    c1, c2, c3 = (next(g for g in plan.gaps.values() if g.criterion_id == c) for c in BRIEF_IDS)
    plan.queries = [
        Query("resolved", "en", ("c1",), (c1.id,)),
        Query("input", "en", ("c2",), (c2.id,)),
        Query("open", "en", ("c3",), (c3.id,)),
        Query("shared", "en", ("c1", "c3"), (c1.id, c3.id)),
        Query("carried", "en", ("c1",)),
    ]
    plan.links = {"https://x.example/a": [c1.id], "https://x.example/b": [c3.id]}
    observe(plan, BRIEF, assessment(c1=CriterionStatus.ANSWERED), [], [])  # c1 resolved
    c2.disposition = "needs_human_input"
    assert plan.unserved() == {c1.id, c2.id}
    assert plan.drop_work(plan.unserved()) == ["https://x.example/a"]
    assert [(q.text, q.gap_ids) for q in plan.queries] == [
        ("open", (c3.id,)),
        ("shared", (c3.id,)),
        ("carried", ()),
    ]
    assert plan.unserved() == set()


def test_each_gaps_approach_history_is_bounded_newest_and_unsuccessful_first():
    from research_engine.pipeline.caller import canonical
    from research_engine.pipeline.plan import APPROACH_SEARCHES, GAP_HISTORY_CHARS, _fit_approaches

    def row(kind: str, searches: int, evidence: int) -> dict[str, Any]:
        return {
            "kind": kind,
            "language": "en",
            "searches": [f"{kind} search {i} " + "w" * 60 for i in range(searches)],
            "new_documents": evidence,
            "evidence": evidence,
            "state": "active",
        }

    long = [row("broad", 12, 3), row("site:a.example", 4, 0), row("site:b.example", 2, 0)]
    short = [row("broad", 1, 0)]
    (kept, dropped), (other, none) = _fit_approaches([long, short], 100_000)
    assert len(canonical(kept)) <= GAP_HISTORY_CHARS and none == 0 and other == short
    broad = next(r for r in kept if r["kind"] == "broad")
    assert len(broad["searches"]) <= APPROACH_SEARCHES  # the newest searches
    assert broad["searches"][-1].startswith("broad search 11")
    assert broad["searches_omitted"] == 12 - len(broad["searches"])
    # Under pressure whole approaches go, productive ones first.
    [(tight, gone), _] = _fit_approaches([long, short], 500)
    assert gone >= 1 and all(r["evidence"] == 0 for r in tight)
    assert sum(len(canonical(k)) for k, _ in _fit_approaches([long, short], 500)) <= 500


def test_a_broad_gap_is_divided_once_and_its_parts_keep_its_work_and_history():
    plan = seeded()
    gap = next(iter(plan.gaps.values()))
    plan.queries = [Query("queued", "en", ("c1",), (gap.id,))]
    plan.children = {"t1": {"kind": "proposal", "gaps": [gap.id]}}
    parts = plan.divide(gap.id, ["price per placement", "audience size", "price per placement"])
    assert len(parts) == 2 and gap.id not in plan.gaps
    assert all(plan.gaps[p].derived_from == [gap.id] for p in parts)
    assert plan.queries[0].gap_ids == tuple(parts) and plan.children["t1"]["gaps"] == parts
    assert plan.divide(parts[0], ["a", "b"]) == []  # parts are not divided again
    assert plan.divide(parts[1], ["only one"]) == []
    wire = Plan.from_wire(plan.wire(), new_execution=True)
    assert wire.gaps[parts[0]].derived_from == [gap.id]


@INTEGRATION
async def test_a_divided_gaps_parts_are_planned_and_credited_with_their_own_documents(harness):
    """A gap too broad to act on is divided by the planner; its parts are planned
    next, and the document a part's own search retains counts for that part only."""
    requests: list[dict[str, Any]] = []
    page = "https://rates.example/card"
    web = FakeWeb(
        pages={page: html("Rate card", "Placement costs 40 EUR [c1].")},
        results_by_term={"placement rate card": [page]},
    )

    def planner(request: dict[str, Any]) -> BaseModel:
        requests.append(request)
        now = [g for g in request["gaps"] if g["plan_now"] and g["criterion_id"] == "c1"]
        others = [g for g in request["gaps"] if g["plan_now"] and g["criterion_id"] != "c1"]
        dispose = [
            GapDisposition(gap_ref=g["ref"], kind="not_publicly_available", reason="fixture")
            for g in others
        ]
        if len(requests) == 1:
            division = GapDivision(
                gap_ref=now[0]["ref"],
                parts=["price per placement", "audience size"],
                reason="broad",
            )
            return ResearchPlan(divisions=[division], dispositions=dispose)
        price = [g for g in now if g["text"] == "price per placement"]
        rest = [g for g in now if g not in price]
        return ResearchPlan(
            queries=[
                PlannedQuery(
                    text="placement rate card",
                    language="en",
                    criterion_ids=["c1"],
                    gap_refs=[g["ref"] for g in price],
                )
            ]
            if price
            else [],
            dispositions=dispose
            + [
                GapDisposition(gap_ref=g["ref"], kind="no_further_approach", reason="x")
                for g in rest
            ],
        )

    def assessor(request: dict[str, Any]) -> BaseModel:
        rows = []
        for criterion in request["criteria"]:
            cid = criterion["id"]
            refs = [e["ref"] for e in request.get("evidence", []) if cid in e["criterion_ids"]]
            gaps = [
                GapReport(text=g["text"], continues=g["ref"])
                for g in criterion.get("open_gaps", [])
            ] or [GapReport(text=f"{cid} missing")]
            rows.append(
                CriterionAssessment(
                    criterion_id=cid,
                    state="partial",
                    answer="fixture",
                    evidence_refs=refs,
                    gaps=gaps,
                )
            )
        return RoundAssessment(criteria=rows)

    b = replace(harness.brief(max_rounds=2), required_languages=("en",), source_policy=open_web())
    outcome = await run(
        b, harness.deps(ScriptedModel(handlers(planner=planner, assessor=assessor)), web)
    )

    second = requests[1]
    parts = [g for g in second["gaps"] if g.get("divided_from_earlier_gap")]
    assert sorted(g["text"] for g in parts) == ["audience size", "price per placement"]
    assert ("placement rate card", "en") in web.searches
    async with harness.database.transaction() as session:
        row = await session.get(ResearchRun, outcome.run_id)
        assert row is not None
        saved = Plan.from_wire(row.settings["plan"])
    price = next(g for g in saved.gaps.values() if g.text == "price per placement")
    audience = next(g for g in saved.gaps.values() if g.text == "audience size")
    assert len(price.documents) == 1 and price.dispatched == 1 and price.cited >= 1
    assert price.attempts == 0  # its own evidence, used by the assessment, is progress
    assert audience.documents == [] and audience.cited == 0
    assert "1 gap(s) divided into narrower ones" in outcome.dossier_markdown
