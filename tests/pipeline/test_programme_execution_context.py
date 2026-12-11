"""Corrections after the first live programme execution (P4): the planner's execution
context and the research plan's record, bounded report consolidation, and artifact
rendering.

All providers are simulated; nothing here is evidence of live model behaviour."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from pipeline_harness import PHASE_3
from pydantic import BaseModel
from sqlalchemy import select
from test_programme import CHILD_K, brief, model, planner, tasks, web
from test_research_quality import item
from test_stages import stage

from research_engine.agents.answers import ResearchNarrative
from research_engine.db.models import AgentExecution, ResearchRun
from research_engine.pipeline.brief import Mode, Programme
from research_engine.pipeline.caller import canonical
from research_engine.pipeline.loop import run
from research_engine.pipeline.outcome import StopReason
from research_engine.pipeline.schemas import (
    ConsolidatedReport,
    ContinuationSuggestion,
    ResearchPlan,
)
from research_engine.pipeline.write import Facts, write

INTEGRATION = PHASE_3[0]
DETAIL = " Further documented detail." * 200


# --------------------------------------------------------------------------- writer script


def long_writer(consolidations: list[dict[str, Any]], *, fail: bool = False, length: int = 300):
    """Parts: one statement of ``length`` characters per evidence item (the P4 shape:
    many statements, too long together for one consolidation request). Consolidation: one answer line and
    one table row per criterion; it also returns a section and a drop, which a
    summary consolidation must ignore."""

    def handler(request: dict[str, Any]) -> Any:
        if "statements" in request:
            consolidations.append(request)
            if fail:
                return "{}"  # invalid output: the consolidation fails
            refs = [s["ref"] for s in request["statements"]]
            first: dict[str, str] = {}
            for s in request["statements"]:
                for c in s.get("criterion_ids", ["all criteria"]):
                    first.setdefault(c, s["ref"])
            return ConsolidatedReport.model_validate(
                {
                    "answer": [
                        {"statement_ids": [ref], "text": f"Direct answer for {c}."}
                        for c, ref in first.items()
                    ],
                    "sections": [
                        {"title": "Rewritten section", "items": [{"statement_ids": refs[:1]}]}
                    ],
                    "tables": [
                        {
                            "title": "Comparison by criterion",
                            "columns": ["Criterion", "Finding"],
                            "rows": [
                                {"cells": [c, "documented"], "statement_ids": [ref]}
                                for c, ref in first.items()
                            ],
                        }
                    ],
                    "dropped": [{"statement_id": refs[1], "reason": "duplicate", "by": refs[:1]}],
                }
            )
        return ResearchNarrative.model_validate(
            {
                "sections": [
                    {
                        "title": f"Source of {e['ref']} in part {request.get('part', {}).get('number')}",
                        "requirement_ids": e["criterion_ids"],
                        "statements": [
                            {
                                "text": (e["claim"] + "." + DETAIL)[:length],
                                "evidence_ids": [e["ref"]],
                                "classification": "verified_fact",
                                "qualifications": [],
                            }
                        ],
                    }
                    for e in request["evidence"]
                ]
            }
        )

    return handler


def evidence_across_criteria(count: int = 60, size: int = 250) -> list[Any]:
    """Long claims, so the report is written in parts."""
    return [
        item(
            f"Finding {i:02d} about {'channels' if i % 2 else 'policies'}: " + "x" * size,
            criterion_ids=("c1",) if i % 2 else ("c2",),
            url=f"https://source{i % 5}.example.test/page{i}",
        )
        for i in range(count)
    ]


# --------------------------------------------------------------------------- reporting


@INTEGRATION
async def test_an_oversized_consolidation_still_writes_a_bounded_summary(harness):
    from pipeline_fakes import ScriptedModel

    consolidations: list[dict[str, Any]] = []
    scripted = ScriptedModel({"writer": long_writer(consolidations)})
    limit = 20_000
    s = await stage(harness, model=scripted, max_context_chars=limit)
    evidence = evidence_across_criteria()
    report = await write(s, evidence, Facts("max_rounds", {}, [], {}, 0, 0))

    # Reproduces P4: every statement together exceeds one writer request.
    request = consolidations[-1]
    assert request["scope"]["kind"] == "summary"
    assert request["scope"]["statements_shown"] < request["scope"]["of"] == len(evidence)
    assert len(canonical(request)) <= limit
    shown = {c for st in request["statements"] for c in st["criterion_ids"]}
    assert shown == {"c1", "c2"}  # chosen across all criteria

    # A direct answer and comparisons, while every detailed finding is kept as written.
    assert "Direct answer for c1." in report.markdown
    assert "Direct answer for c2." in report.markdown
    assert "| Criterion | Finding | Sources |" in report.markdown
    for e in evidence:
        assert e.claim in report.markdown
    assert "Rewritten section" not in report.markdown
    # The executive summary stands alone: answer, coverage and its own sources.
    assert "Direct answer for c1." in report.summary and "## Sources" in report.summary
    assert "No direct answer" not in report.summary
    assert any(n.startswith("Summary consolidation") and str(limit) in n for n in report.notes)


@INTEGRATION
async def test_a_failed_consolidation_is_recorded_not_silent(harness):
    from pipeline_fakes import ScriptedModel

    consolidations: list[dict[str, Any]] = []
    scripted = ScriptedModel({"writer": long_writer(consolidations, fail=True)})
    s = await stage(harness, model=scripted, max_context_chars=20_000)
    evidence = evidence_across_criteria()
    report = await write(s, evidence, Facts("max_rounds", {}, [], {}, 0, 0))

    assert consolidations  # it was attempted
    assert "No direct answer was written: the consolidation call failed" in report.summary
    assert "Coverage:" in report.summary  # never the coverage line alone
    assert any(n.startswith("Degraded") for n in report.notes)
    for e in evidence:
        assert e.claim in report.markdown


@INTEGRATION
async def test_a_report_that_fits_is_consolidated_as_before(harness):
    from pipeline_fakes import ScriptedModel

    consolidations: list[dict[str, Any]] = []
    scripted = ScriptedModel({"writer": long_writer(consolidations)})
    s = await stage(harness, model=scripted, max_context_chars=60_000)
    # The evidence needs parts (with the margin for earlier statements); the parts'
    # statements fit one consolidation request.
    evidence = evidence_across_criteria(60, size=800)
    report = await write(s, evidence, Facts("max_rounds", {}, [], {}, 0, 0))
    assert consolidations and "scope" not in consolidations[-1]
    assert "Rewritten section" in report.markdown
    assert any(n.startswith("Consolidated") for n in report.notes)


# --------------------------------------------------------------------------- programme execution


def deciding(*, continue_child: bool) -> Any:
    """The programme's planner: suggests continuing I1 for every gap to plan now, or
    returns nothing for them (a reply that leaves gaps without work)."""

    def handler(request: dict[str, Any]) -> BaseModel:
        handler.requests.append(request)  # type: ignore[attr-defined]
        if "c1" not in [c["id"] for c in request["criteria"]]:
            return planner(request)  # a child's planner
        now = [g["ref"] for g in request["gaps"] if g["plan_now"]]
        continuations = (
            [
                ContinuationSuggestion(
                    ref="I1", gap_refs=now, reason="Creator fees are still missing"
                )
            ]
            if continue_child and now
            else []
        )
        return ResearchPlan(continuations=continuations)

    handler.requests = []  # type: ignore[attr-defined]
    return handler


async def first_execution(harness) -> Any:
    """A full programme execution whose child (authorised by the brief) runs once."""
    b = brief(harness, CHILD_K, max_rounds=1)
    await run(b, harness.deps(model(), web()))
    return b


def retained_propose(b: Any) -> Any:
    return replace(
        b,
        mode=Mode.RETAINED_ONLY,
        limits=replace(b.limits, max_rounds=3),
        # The child is known from the first execution, not declared again.
        programme=Programme(decomposition="propose", max_proposals=3),
    )


@INTEGRATION
async def test_a_retained_only_programme_tells_the_planner_what_it_can_do(harness, tmp_path):
    b = await first_execution(harness)
    nxt = retained_propose(b)
    decide = deciding(continue_child=True)
    consolidations: list[dict[str, Any]] = []
    # Three long statements, one part each, do not fit one consolidation request.
    scripted = model(planner=decide, writer=long_writer(consolidations, length=4_100))
    deps = replace(
        harness.deps(scripted, web(), profiles={"writer": {"max_context_chars": 12_600}}),
        artifact_dir=tmp_path,
    )
    outcome = await run(nxt, deps)

    # Nothing changed since the first execution's assessment: it is not assessed
    # again. The open gaps are planned once, by code's decision.
    programme_requests = [r for r in decide.requests if "c1" in [c["id"] for c in r["criteria"]]]
    assert len(programme_requests) == 1
    request = programme_requests[0]
    execution = request["execution"]
    assert execution["mode"] == "retained_only"
    assert set(execution["unavailable_actions"]) >= {"search", "fetch", "follow_links"}
    assert "retained_only" in execution["unavailable_actions"]["search"]
    assert "propose_investigations" in execution["available_actions"]
    assert "run_authorised_children" in execution["unavailable_actions"]
    assert execution["proposals"] == {
        "permitted": 3,
        "accepted_in_this_execution": 0,
        "remaining": 3,
    }
    [child] = request["investigations"]
    assert child["ref"] == "I1" and child["state"] == "awaiting_authorisation"
    assert "task" not in child and request["refs"]["I1"] == "investigation"
    assert request["researched_here"] == ["c1", "c2"] and request["gaps"]

    # No research was repeated: no search, fetch, extraction, verification or assessment.
    roles = [role for role, _ in scripted.calls]
    assert outcome.searches == 0 and outcome.fetches == 0
    assert not {"extractor", "verifier", "assessor"} & set(roles)
    # Every open gap now waits for a person's decision on the child.
    assert outcome.stop is StopReason.AWAITING_APPROVAL

    # The suggestion is recorded on the child and in the plan; it authorises nothing.
    _, kids = await tasks(harness, nxt)
    [suggested] = kids[0].provenance["continuation_suggested"]
    assert suggested["reason"] == "Creator fees are still missing"
    assert kids[0].provenance["authorisations"][-1].get("run_id")  # only the spent one
    async with harness.database.transaction() as session:
        parent = await session.get(ResearchRun, outcome.run_id)
        assert parent is not None
        children = parent.settings["plan"]["children"]
    assert children[str(kids[0].id)]["kind"] == "continuation"

    # Deliverables: the oversized report path, planning in the dossier, outstanding
    # work in the report, and a programme summary naming only files that exist.
    assert consolidations and consolidations[-1]["scope"]["kind"] == "summary"
    assert "Direct answer for" in outcome.summary_markdown
    dossier = outcome.dossier_markdown
    assert "## Planning" in dossier and "Round 1: planned" in dossier
    assert "Report synthesis: Summary consolidation" in dossier
    assert "## Searches in this execution\n\n- none" in dossier
    assert "Other executions of this project ran" in dossier
    assert "## Outstanding research" in outcome.report_markdown
    assert "awaiting approval" in outcome.report_markdown
    top, _ = await tasks(harness, nxt)
    summary = (tmp_path / "pipeline" / f"programme-{top.id}.md").read_text()
    assert "Continuation suggested by execution" in summary
    assert "Open gaps in the latest research plan" in summary
    for name in [
        n
        for line in summary.splitlines()
        if "; files " in line
        for n in line.split("; files ")[1].split(", ")
    ]:
        assert name == "none" or (tmp_path / "pipeline" / name).exists()


@INTEGRATION
async def test_gaps_the_planner_leaves_without_work_are_recorded(harness):
    b = await first_execution(harness)
    decide = deciding(continue_child=False)
    outcome = await run(retained_propose(b), harness.deps(model(planner=decide), web()))
    programme_requests = [r for r in decide.requests if "c1" in [c["id"] for c in r["criteria"]]]
    # One correction attempt names the missing gaps; then a planning limitation.
    assert len(programme_requests) == 2
    assert programme_requests[1]["correction"]["missing_gaps"]
    assert "left without work (planning limitation)" in outcome.dossier_markdown
    assert outcome.stop is StopReason.EXHAUSTED  # never "sufficient"
    assert outcome.coverage != "sufficient"


@INTEGRATION
async def test_a_full_programme_execution_offers_searching(harness):
    decide = deciding(continue_child=False)
    b = brief(harness, CHILD_K, max_rounds=1, max_searches=7)
    b = replace(b, programme=replace(b.programme, decomposition="propose"))
    await run(b, harness.deps(model(planner=decide), web()))
    first = next(r for r in decide.requests if "c1" in [c["id"] for c in r["criteria"]])
    execution = first["execution"]
    assert execution["mode"] == "full"
    assert {"search", "fetch", "follow_links"} <= set(execution["available_actions"])
    assert execution["searches_left"] <= 7
    states = {i["state"] for i in first["investigations"]}
    assert states <= {"authorised", "running", "ran_in_this_execution"}


@INTEGRATION
async def test_simple_investigations_plan_with_their_own_capabilities(harness):
    scripted = model()
    await run(replace(brief(harness), programme=None), harness.deps(scripted, web()))
    plans = [r for role, r in scripted.calls if role == "planner"]
    assert plans and all("investigations" not in r for r in plans)
    assert all("propose_investigations" not in r["execution"]["available_actions"] for r in plans)
    assessed = [r for role, r in scripted.calls if role == "assessor"]
    assert assessed and all("execution" not in r for r in assessed)


@INTEGRATION
async def test_earlier_executions_records_are_untouched(harness):
    b = await first_execution(harness)
    async with harness.database.transaction() as session:
        before = {
            (str(r.id), r.status, str(sorted(r.settings.items())))
            for r in await session.scalars(select(ResearchRun))
        }
        calls_before = len(list(await session.scalars(select(AgentExecution.id))))
    outcome = await run(
        retained_propose(b), harness.deps(model(planner=deciding(continue_child=True)), web())
    )
    async with harness.database.transaction() as session:
        after = {
            (str(r.id), r.status, str(sorted(r.settings.items())))
            for r in await session.scalars(select(ResearchRun))
            if r.id != outcome.run_id
        }
        new_calls = list(
            await session.scalars(
                select(AgentExecution.agent).where(AgentExecution.run_id == outcome.run_id)
            )
        )
        calls_after = len(list(await session.scalars(select(AgentExecution.id))))
    assert after == before
    assert calls_after == calls_before + len(new_calls)
    assert set(new_calls) <= {"planner", "writer"}
