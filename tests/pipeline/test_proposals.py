"""P3: proposed child investigations (propose mode only), their deterministic checks,
a person's decisions, and the living programme summary.

All providers are simulated; nothing here is evidence of live model behaviour."""

from __future__ import annotations

import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from pipeline_harness import PHASE_3
from pydantic import BaseModel
from sqlalchemy import select
from test_programme import CHILD_K, brief, model, planner, tasks, web

from research_engine.db.models import ResearchRun, ResearchTask
from research_engine.pipeline import investigations
from research_engine.pipeline.brief import Programme
from research_engine.pipeline.errors import ConfigError
from research_engine.pipeline.loop import run
from research_engine.pipeline.outcome import CriterionState, CriterionStatus, StopReason
from research_engine.pipeline.programme import Child, check
from research_engine.pipeline.schemas import (
    ProposedCriterion,
    ProposedInvestigation,
    ResearchPlan,
)

INTEGRATION = PHASE_3[0]
PROGRAMME = uuid.UUID(int=7)


def proposal(
    question: str = "Which creator sponsorship offers exist, and on what terms?",
    criteria: tuple[tuple[str, str, tuple[str, ...]], ...] = (
        ("p1", "Creator sponsorship terms", ("c1",)),
    ),
    takes_over: tuple[str, ...] = (),
) -> ProposedInvestigation:
    return ProposedInvestigation(
        question=question,
        criteria=[ProposedCriterion(id=i, text=t, contributes_to=list(c)) for i, t, c in criteria],
        takes_over=list(takes_over),
        reason="Named creators are missing for c1",
        requested_usd=0.3,
    )


def states(**overrides: CriterionState) -> dict[str, CriterionState]:
    base = {
        "c1": CriterionState(
            "c1", CriterionStatus.PARTIAL, "Some", gaps=("Named creators missing",)
        ),
        "c2": CriterionState("c2", CriterionStatus.PARTIAL, "Some", gaps=("Fees missing",)),
    }
    return {**base, **overrides}


def existing(
    question: str,
    texts: list[str],
    contributes: set[str],
    takes: frozenset[str] = frozenset(),
    *,
    status: str = "pending",
    key: str = "",
) -> Child:
    return Child(
        uuid.uuid4(),
        status,
        {
            "question": question,
            "criteria": {f"x{i}": {"key": f"k{i}", "text": t} for i, t in enumerate(texts)},
            "contributes_to": sorted(contributes),
            "takes_over": sorted(takes),
            "key": key,
        },
    )


# --------------------------------------------------------------------------- checks


def test_a_proposal_needs_an_open_gap_on_every_criterion_it_names(harness_free_brief):
    b = harness_free_brief
    assert check(b, proposal(), states(), [], PROGRAMME)[0] is None
    answered = states(c1=CriterionState("c1", CriterionStatus.ANSWERED, "Done"))
    assert "no open gap" in (check(b, proposal(), answered, [], PROGRAMME)[0] or "")
    exhausted = states(
        c1=CriterionState("c1", CriterionStatus.PARTIAL, "Some", gaps=("x",), search_value="none")
    )
    assert "no recorded gap" in (check(b, proposal(), exhausted, [], PROGRAMME)[0] or "")
    unknown = proposal(criteria=(("p1", "Creator terms", ("c9",)),))
    assert "unknown" in (check(b, unknown, states(), [], PROGRAMME)[0] or "")


def test_ownership_and_exact_duplicates_are_refused(harness_free_brief):
    b = harness_free_brief
    from research_engine.pipeline.corpus import criterion_key

    c2 = criterion_key(b.criteria[1])
    holder = existing("Fees?", ["Fees"], {c2}, frozenset({c2}))
    taking = proposal(criteria=(("p1", "Advertising fee terms", ("c2",)),), takes_over=("c2",))
    assert "held by another open child" in (
        check(b, taking, states(), [holder], PROGRAMME)[0] or ""
    )
    _, key = check(b, proposal(), states(), [], PROGRAMME)
    cancelled = existing("Other", ["Other"], set(), status="cancelled", key=key)
    assert "duplicates" in (check(b, proposal(), states(), [cancelled], PROGRAMME)[0] or "")


def test_shared_vocabulary_alone_never_refuses_a_proposal(harness_free_brief):
    b = harness_free_brief
    from research_engine.pipeline.corpus import criterion_key

    c1 = criterion_key(b.criteria[0])
    near = existing(
        "Which creator sponsorship offers exist, and on which terms?",
        ["Creator sponsorship terms and prices"],
        {c1},
    )
    # Same question, criteria, contributions and takeover: equivalent, refused.
    same = proposal(criteria=(("p1", "Creator sponsorship terms and prices", ("c1",)),))
    assert "equivalent" in (check(b, same, states(), [near], PROGRAMME)[0] or "")
    # Same words, but it informs a different programme criterion: accepted.
    other_target = proposal(criteria=(("p1", "Creator sponsorship terms and prices", ("c2",)),))
    assert check(b, other_target, states(), [near], PROGRAMME)[0] is None
    # Same question, a genuinely different criterion: accepted.
    other_objective = proposal(criteria=(("p1", "Audience size of each creator", ("c1",)),))
    assert check(b, other_objective, states(), [near], PROGRAMME)[0] is None
    # Similar criterion, different question: accepted.
    other_question = proposal(
        question="Which newsletters sell sponsored placements?",
        criteria=(("p1", "Creator sponsorship terms and prices", ("c1",)),),
    )
    assert check(b, other_question, states(), [near], PROGRAMME)[0] is None


@pytest.fixture
def harness_free_brief():
    from pipeline_harness import Harness

    return Harness(None, SimpleProject(), Path("/nonexistent")).brief(  # type: ignore[arg-type]
        criteria=("Community channels and their rules", "Advertising policies")
    )


class SimpleProject:
    id = uuid.UUID(int=1)


# --------------------------------------------------------------------------- lifecycle


def proposing(*items: ProposedInvestigation):
    """The programme's planner, also proposing ``items`` in its first planning only,
    each serving the gaps of the criteria it contributes to."""

    def handler(request: dict[str, Any]) -> BaseModel:
        handler.requests.append(request)  # type: ignore[attr-defined]
        value = planner(request)
        assert isinstance(value, ResearchPlan)
        if not {"c1", "c2"} & {c["id"] for c in request["criteria"]}:
            return value  # a child's planner
        programme = [r for r in handler.requests if "c1" in [c["id"] for c in r["criteria"]]]
        if len(programme) > 1:
            return value
        refs = {g["criterion_id"]: g["ref"] for g in request["gaps"]}
        proposals = [
            item.model_copy(
                update={
                    "gap_refs": [
                        refs[c] for k in item.criteria for c in k.contributes_to if c in refs
                    ]
                }
            )
            for item in items
        ]
        return value.model_copy(update={"investigations": proposals})

    handler.requests = []  # type: ignore[attr-defined]
    return handler


def propose_brief(harness, **settings: Any):
    b = brief(harness, max_rounds=3)
    return replace(
        b, programme=Programme(decomposition="propose", max_proposals=settings.get("limit", 2))
    )


@INTEGRATION
async def test_proposals_stop_the_programme_until_a_person_decides(harness, tmp_path):
    second = proposal(
        question="Which forums sell sponsor badges?",
        criteria=(("p1", "Forum sponsorship terms", ("c1",)),),
    )
    first = proposal()
    duplicate = proposal()  # the same objective twice in one reply
    assess = proposing(first, second, duplicate)
    b = propose_brief(harness)
    deps = replace(harness.deps(model(planner=assess), web()), artifact_dir=tmp_path)
    outcome = await run(b, deps)

    # Nothing else is researchable: the c1 gap waits for the proposals' decision.
    assert outcome.stop is StopReason.AWAITING_APPROVAL and outcome.rounds == 1
    assert outcome.blocked_reason == "proposal"
    top, kids = await tasks(harness, b)
    kids.sort(key=lambda k: k.text != first.question)  # same transaction: order by question
    assert top.status == "blocked" and top.provenance["blocked_reason"] == "proposal"
    assert [k.status for k in kids] == ["blocked", "blocked"]
    assert all(k.provenance["authorisations"] == [] for k in kids)
    assert [r["reason"] for r in top.provenance["rejected_proposals"]] == [
        f"it duplicates investigation {kids[0].id}"
    ]
    async with harness.database.transaction() as session:
        children = await session.scalars(
            select(ResearchRun).where(ResearchRun.settings.has_key("programme_run"))
        )
        assert list(children) == []  # nothing is spent on a proposal

    summary = (tmp_path / "pipeline" / f"programme-{top.id}.md").read_text()
    assert "Proposed ($0.3 requested)" in summary and "blocked (proposal)" in summary

    # The programme waits for a person.
    with pytest.raises(ConfigError, match="proposal"):
        await run(b, harness.deps(model(planner=proposing()), web()))

    async with harness.database.transaction() as session:
        await investigations.approve(session, kids[0].id, "0.3")
    top, _ = await tasks(harness, b)
    assert top.status == "blocked"  # the second proposal still awaits a decision
    async with harness.database.transaction() as session:
        await investigations.reject(session, kids[1].id)
    top, kids = await tasks(harness, b)
    kids.sort(key=lambda k: k.text != first.question)
    assert top.status == "pending" and [k.status for k in kids] == ["pending", "cancelled"]

    # The next execution runs only the approved child; refusals are shown again.
    nxt = proposing()
    again = await run(b, replace(harness.deps(model(planner=nxt), web()), artifact_dir=tmp_path))
    async with harness.database.transaction() as session:
        ran = list(
            await session.scalars(
                select(ResearchRun).where(
                    ResearchRun.settings["programme_run"].astext == str(again.run_id)
                )
            )
        )
    assert [r.settings["investigation_task"] for r in ran] == [str(kids[0].id)]
    programme_requests = [r for r in nxt.requests if "c1" in [c["id"] for c in r["criteria"]]]
    assert programme_requests[0]["rejected_proposals"][0]["question"] == first.question
    summary = (tmp_path / "pipeline" / f"programme-{top.id}.md").read_text()
    assert f"Execution {ran[0].id}" in summary


@INTEGRATION
async def test_the_proposal_limit_holds_per_execution(harness):
    many = [
        proposal(
            question=f"Which {topic} accept sponsorship?",
            criteria=(("p1", f"{topic.title()} sponsorship terms", ("c1",)),),
        )
        for topic in ("creators", "forums", "newsletters")
    ]
    b = propose_brief(harness, limit=1)
    await run(b, harness.deps(model(planner=proposing(*many)), web()))
    top, kids = await tasks(harness, b)
    assert len(kids) == 1
    assert sum("limit" in r["reason"] for r in top.provenance["rejected_proposals"]) == 2


@INTEGRATION
async def test_programmes_without_propose_mode_never_offer_proposals(harness):
    scripted = model()
    await run(brief(harness, CHILD_K), harness.deps(scripted, web()))
    programme_requests = [
        r
        for role, r in scripted.calls
        if role == "planner" and "c1" in [c["id"] for c in r["criteria"]]
    ]
    assert programme_requests and all("rejected_proposals" not in r for r in programme_requests)
    assert all(
        "propose_investigations" not in r["execution"]["available_actions"]
        for r in programme_requests
    )


@INTEGRATION
async def test_a_person_closes_reopens_blocks_and_authorises(harness):
    b = brief(harness, replace(CHILD_K, max_usd=None))
    await run(b, harness.deps(model(), web()))
    _, kids = await tasks(harness, b)
    child = kids[0].id
    async with harness.database.transaction() as session:
        with pytest.raises(ConfigError, match="awaiting_input"):
            await investigations.block(session, child, "because")
    async with harness.database.transaction() as session:
        await investigations.block(session, child, "access_blocked")
    async with harness.database.transaction() as session:
        with pytest.raises(ConfigError, match="reopen or approve"):
            await investigations.authorise(session, child, "0.2")
    async with harness.database.transaction() as session:
        await investigations.reopen(session, child)
        await investigations.authorise(session, child, "0.2")
    async with harness.database.transaction() as session:
        task = await session.get(ResearchTask, child)
        assert task is not None and task.status == "pending"
        assert [a["usd"] for a in task.provenance["authorisations"]] == ["0.2"]
        await investigations.close(session, child)
    async with harness.database.transaction() as session:
        task = await session.get(ResearchTask, child)
        assert task is not None and task.status == "completed"
    # A closed child never runs, even with an authorisation.
    outcome = await run(b, harness.deps(model(), web()))
    async with harness.database.transaction() as session:
        ran = list(
            await session.scalars(
                select(ResearchRun).where(
                    ResearchRun.settings["programme_run"].astext == str(outcome.run_id)
                )
            )
        )
    assert ran == []
