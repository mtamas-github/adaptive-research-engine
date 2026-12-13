"""The research loop (plan §4.4; docs/deterministic-execution-audit.md §8).

``run`` opens or resumes a run, researches within the brief's mode, saves how
research ended, checks integrity, reloads the corpus and writes the report.

Code controls every step; models only extract, verify, assess, plan and write.
Each round, in a fixed order:

1. a programme runs its authorised children first (``programme.investigate``),
   then processes retained work and reintegrates child findings;
2. the planner runs when gaps of the research plan need planning, or new unread
   links could serve open gaps (``pipeline.plan``); proposals and continuations
   are recorded for a person;
3. full mode only: known URLs, selected links and the plan's queued searches;
4. the assessor assesses when evidence changed or work ran; the plan opens,
   restates and resolves gaps and records progress (``pipeline.work``);
5. the round and its plan are saved, and the stop is derived from the gaps'
   statuses: research continues while any gap has runnable work or can be planned.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from decimal import Decimal
from pathlib import Path
from typing import Any

from research_engine.config import ModelProfile
from research_engine.db.session import Database
from research_engine.pipeline import programme
from research_engine.pipeline.assess import assess
from research_engine.pipeline.boundary import FetchPort, ModelPort, Role, SearchPort
from research_engine.pipeline.brief import Brief, Mode
from research_engine.pipeline.caller import Caller
from research_engine.pipeline.corpus import Corpus
from research_engine.pipeline.discovery import (
    Candidate,
    carried_held,
    known_candidates,
    query_identity,
    required_language_queries,
    search,
    unattempted,
)
from research_engine.pipeline.errors import IntegrityViolation, ProviderUnavailable, ResourceLimit
from research_engine.pipeline.extract import ExtractSummary, extract
from research_engine.pipeline.follow import offers, pending, pending_count, release, settle
from research_engine.pipeline.investigations import derive_coverage
from research_engine.pipeline.knowledge import Assessment, EvidenceItem, Knowledge, signature
from research_engine.pipeline.ledger import Ledger
from research_engine.pipeline.outcome import (
    NOT_ASSESSED,
    CriterionState,
    CriterionStatus,
    RunOutcome,
    StopReason,
    from_json,
    to_json,
)
from research_engine.pipeline.plan import due, research_plan
from research_engine.pipeline.policy import policy_digest
from research_engine.pipeline.repository import HEARTBEAT_SECONDS, Repository, new_owner
from research_engine.pipeline.retain import RetainSummary, retain
from research_engine.pipeline.stage import Stage
from research_engine.pipeline.verify import verify
from research_engine.pipeline.work import (
    DOCUMENTS_KEPT,
    Context,
    Plan,
    Status,
    classify,
    limit_reached,
    observe,
    outstanding,
    seed,
    stop_reason,
)
from research_engine.pipeline.write import Facts, render_dossier, write

PROMPTS = Path(__file__).parent / "prompts"
ROLES: tuple[Role, ...] = ("planner", "extractor", "verifier", "assessor", "writer")


def load_prompts() -> dict[Role, str]:
    return {role: (PROMPTS / f"{role}.txt").read_text() for role in ROLES}


@dataclass(frozen=True)
class Deps:
    db: Database
    storage_dir: Path
    profiles: Mapping[Role, ModelProfile]
    model: ModelPort
    search: SearchPort
    fetch: FetchPort
    search_usd_per_credit: float = 0.008
    prompts: Mapping[Role, str] = field(default_factory=load_prompts)
    # When set, the report, executive summary and dossier of every run (children
    # included) are written to ``<artifact_dir>/pipeline/<run>.{md,summary.md,dossier.md}``.
    artifact_dir: Path | None = None
    # The driver executing runs with these deps (``repository.new_owner``). Set once
    # per top-level execution; its child runs share it, and so its ownership.
    owner: str | None = None
    heartbeat_seconds: float = HEARTBEAT_SECONDS


async def run(
    brief: Brief,
    deps: Deps,
    *,
    run_id: uuid.UUID | None = None,
) -> RunOutcome:
    """Run or resume one factual investigation.

    - ``run_id=None`` starts a new run from the project's admissible knowledge.
    - An existing ``run_id`` resumes it; the brief fingerprint (including the mode)
      must match, otherwise ``ConfigError``. A finished run returns its stored
      outcome without any dispatch.
    - The research outcome is persisted before the writer runs; the report is written
      from the reloaded corpus. Only an integrity failure sets a review reason.
    """
    if deps.owner is None:  # the top-level execution: own, renew and release
        deps = replace(deps, owner=new_owner())
        repo = Repository(deps.db, deps.owner)
        heartbeat = asyncio.create_task(_heartbeat(repo, deps.heartbeat_seconds))
        try:
            return await _execute(brief, deps, repo, run_id)
        finally:
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)
            await repo.release()
    return await _execute(brief, deps, Repository(deps.db, deps.owner), run_id)


async def _heartbeat(repo: Repository, seconds: float) -> None:
    """Renew this driver's leases while it executes. A lease that already expired is
    not revived: the driver then stops at its next dispatch or save."""
    while True:
        await asyncio.sleep(seconds)
        await repo.renew()


async def _execute(
    brief: Brief, deps: Deps, repo: Repository, run_id: uuid.UUID | None
) -> RunOutcome:
    state = await repo.open(brief, run_id)
    if state.outcome is not None:
        return save_files(from_json(state.outcome), deps.artifact_dir)
    ledger = Ledger(brief.limits, totals=state.totals, active_seconds=state.active_seconds)
    prompts = deps.prompts
    if brief.programme is not None:  # programme runs only; simple runs are unchanged
        addendum = PROGRAMME_ADDENDUM
        if brief.programme.decomposition == "propose":
            addendum += "\n\n" + PROPOSALS_ADDENDUM
        prompts = {**prompts, "planner": prompts["planner"] + "\n\n" + addendum}
    caller = Caller(deps.model, deps.profiles, prompts, ledger, repo, state, policy_hash(brief))
    stage = Stage(
        brief,
        state,
        repo,
        Corpus(deps.db, deps.storage_dir),
        ledger,
        caller,
        deps.search,
        deps.fetch,
        Decimal(str(deps.search_usd_per_credit)),
    )
    if brief.programme is not None:

        async def runner(child: Brief, child_run: uuid.UUID) -> RunOutcome:
            outcome = await run(child, deps, run_id=child_run)
            await programme.write_summary(deps.db, brief, deps.artifact_dir)
            return outcome

        stage = replace(stage, isolated=True, runner=runner)
    elif state.programme_run:  # a child works on its own criteria only
        stage = replace(stage, isolated=True)
    knowledge = Knowledge(deps.db)
    if state.research is None:
        stop, rounds, review = await research(stage, knowledge)
        ended: dict[str, Any] = {"stop": stop.value, "rounds": rounds, "review_reason": review}
        if brief.programme is not None and stop in REASSESSABLE:
            ended["stale"] = not await _reassess(stage, knowledge, rounds)
        await repo.save_research(state, ended, ledger.active_seconds)
    else:
        ended = state.research
    outcome = save_files(await report(stage, knowledge, ended), deps.artifact_dir)
    await programme.write_summary(deps.db, brief, deps.artifact_dir)
    return outcome


def save_files(outcome: RunOutcome, artifact_dir: Path | None) -> RunOutcome:
    if artifact_dir is None:
        return outcome
    folder = artifact_dir / "pipeline"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{outcome.run_id}.md").write_text(outcome.report_markdown)
    if outcome.summary_markdown:
        (folder / f"{outcome.run_id}.summary.md").write_text(outcome.summary_markdown)
    if outcome.dossier_markdown:
        (folder / f"{outcome.run_id}.dossier.md").write_text(outcome.dossier_markdown)
    return outcome


PROGRAMME_ADDENDUM = (PROMPTS / "planner_programme.txt").read_text()
PROPOSALS_ADDENDUM = (PROMPTS / "planner_proposals.txt").read_text()


def policy_hash(brief: Brief) -> str:
    return policy_digest(brief.source_policy)


# --------------------------------------------------------------------------- research


async def research(stage: Stage, knowledge: Knowledge) -> tuple[StopReason, int, str | None]:
    brief, run_state = stage.brief, stage.run
    round_no = run_state.round
    if brief.mode is Mode.SYNTHESIS_ONLY:
        return StopReason.REPORT_ONLY, round_no, None
    try:
        if run_state.current_child:
            await programme.recover(stage)
        plan = await load_plan(stage, knowledge)
        while round_no < brief.limits.max_rounds:
            round_no += 1
            stop = await _round(stage, knowledge, round_no, plan)
            if stop is not None:
                return stop, round_no, None
        return StopReason.MAX_ROUNDS, round_no, None
    except ResourceLimit:
        return StopReason.RESOURCE_LIMIT, round_no, None
    except ProviderUnavailable:
        return StopReason.PROVIDER_UNAVAILABLE, round_no, None
    except IntegrityViolation as breach:
        return StopReason.INTEGRITY_FAILURE, round_no, f"Integrity failure: {breach}"


async def load_plan(stage: Stage, knowledge: Knowledge) -> Plan:
    """The run's own plan when resuming (or reporting); else the plan of the
    previous run of the same investigation, continued; seeded so every
    incomplete criterion has a gap."""
    saved = await stage.repo.saved_plan(stage.run)
    if saved is not None:
        plan = Plan.from_wire(saved)
    else:
        plan = Plan.from_wire(await stage.repo.previous_plan(stage.run), new_execution=True)
        held = await carried_held(stage, plan.queries)
        if held:
            plan.queries = [q for q in plan.queries if q not in held]
            plan.log.append({"held": [q.text for q in held]})
    seed(plan, stage.brief, await knowledge.latest_assessment(stage.brief))
    return plan


async def views(stage: Stage) -> tuple[Stage, Stage | None]:
    """The stage over the whole brief, with what this execution can do now, and the
    research view: the criteria it researches itself (``programme.refresh``)."""
    if stage.brief.programme is not None:
        return await programme.refresh(stage)
    context = programme.execution_context(stage, [], {}, set(), owns=True)
    stage = replace(stage, execution=context)
    return stage, stage


async def _round(
    stage: Stage, knowledge: Knowledge, round_no: int, plan: Plan
) -> StopReason | None:
    brief = stage.brief
    worked = ran = False
    if brief.programme is not None:
        # Authorised children first: nothing planned or proposed in this round can
        # pre-empt them, and the programme's own work cannot spend their allocation.
        stage, _ = await views(stage)
        worked = ran = bool(await programme.investigate(stage))
    stage, work = await views(stage)
    worked = await _process(stage, work) or worked
    if brief.programme is not None:
        worked = await programme.reintegrate(stage) or worked
    previous = await knowledge.latest_assessment(brief)
    if ran:
        previous = await _refresh(stage, knowledge, plan, previous, round_no)
    statuses = await _statuses(stage, work, plan, previous)
    if due(statuses) or await _fresh_links(work, plan, statuses):
        planned = await research_plan(stage, work, plan, statuses, previous, round_no)
        if planned.proposals:
            created = await programme.consider(
                stage,
                [p for p, _ in planned.proposals],
                _gap_states(brief, plan, previous),
                round_no,
            )
            for (_, gaps), task in zip(planned.proposals, created, strict=True):
                if task is not None:
                    plan.children[task] = {"kind": "proposal", "gaps": gaps}
        if planned.continuations:
            await programme.suggest_continuations(stage, planned.continuations, round_no)
            for task, _, gaps in planned.continuations:
                plan.children[task] = {"kind": "continuation", "gaps": gaps}
        await stage.repo.save_plan(stage.run, plan.wire())
        stage, work = await views(stage)
    if brief.mode is Mode.FULL and work is not None:
        worked = await _discover(stage, work, plan, previous) or worked
        await stage.repo.save_plan(stage.run, plan.wire())
    evidence = await knowledge.evidence(brief)
    changed = bool(evidence) and (previous is None or previous.signature != signature(evidence))
    answered = False
    if changed or worked:
        result = await assess(stage, knowledge, previous, _open_gaps(plan))
        await knowledge.save_assessment(stage.run, brief, round_no, result.assessment)
        observe(plan, brief, result.assessment, result.gaps, evidence)
        answered = await _complete(stage, knowledge, result.assessment)
        previous = result.assessment
    stage, work = await views(stage)
    statuses = await _statuses(stage, work, plan, previous)
    await release(work or stage, limit_reached(plan, statuses))
    await stage.repo.save_round(stage.run, round_no, plan.wire(), stage.ledger.active_seconds)
    if answered:
        return StopReason.ANSWERED
    stop = stop_reason(statuses, _all_answered(brief, previous))
    if stop is StopReason.DEFERRED and brief.mode is Mode.FULL and work is not None:
        return StopReason.RESOURCE_LIMIT  # searches and fetches are used up
    return stop


async def _refresh(
    stage: Stage, knowledge: Knowledge, plan: Plan, previous: Assessment | None, round_no: int
) -> Assessment | None:
    """After a child ran: reassess the programme criteria it informs, so the gaps and
    the planner reflect what the child established and could not establish before
    the programme plans more research. The round's own assessment still follows."""
    affected = await programme.affected_criteria(stage)
    criteria = tuple(c for c in stage.brief.criteria if c.criterion_id in affected)
    if not criteria:
        return previous
    part = replace(stage, brief=replace(stage.brief, criteria=criteria, programme=None))
    gaps = {cid: g for cid, g in _open_gaps(plan).items() if cid in affected}
    result = await assess(part, knowledge, previous, gaps)
    await knowledge.save_assessment(stage.run, part.brief, round_no, result.assessment, True)
    observe(plan, part.brief, result.assessment, result.gaps, await knowledge.evidence(part.brief))
    states = {**(previous.states if previous else {}), **result.assessment.states}
    merged = {
        c.criterion_id: states[c.criterion_id]
        for c in stage.brief.criteria
        if c.criterion_id in states
    }
    return Assessment(merged, previous.signature if previous else "")


async def _discover(stage: Stage, work: Stage, plan: Plan, previous: Assessment | None) -> bool:
    """Known URLs, selected links and the plan's queued searches, within the round's
    document slots; the gaps whose work ran are marked."""
    worked = False
    known = await known_candidates(work)
    if known:
        await retain(work, known)
        await _process(stage, work)
        worked = True
    queued = programme.owned_queries(plan.queries, work) if work is not stage else plan.queries
    states = {cid: s.status for cid, s in previous.states.items()} if previous else {}
    values = {cid: s.search_value for cid, s in previous.states.items()} if previous else {}
    todo = await unattempted(work, queued + required_language_queries(work.brief), states, values)
    slots, links = stage.brief.limits.documents_per_round, await pending(work)
    # Scheduling, not a quota: with searches to run, selected links start with half
    # the round's documents, and any slot search leaves unused goes back to links.
    first = links[: slots // 2 if todo else slots]
    # The gaps are marked worked before any dispatch and the plan saved, so a run
    # resumed after a crash waits for the assessment instead of planning them again.
    for query in todo:
        _mark(plan, query.gap_ids)
    for candidate in first:
        _mark(plan, plan.links.get(candidate.url, ()))
    if todo or first:
        await stage.repo.save_plan(stage.run, plan.wire())
    followed = await _follow(work, plan, first)
    if todo:
        chosen = await search(work, todo, slots - len(first))
        _credit(plan, chosen, await retain(work, chosen))
        spare = slots - len(first) - len(chosen)
        more = links[len(first) : len(first) + max(spare, 0)]
        for candidate in more:
            _mark(plan, plan.links.get(candidate.url, ()))
        followed += await _follow(work, plan, more)
        sent = {query_identity(work.brief, q) for q in todo}
        plan.queries = [q for q in plan.queries if query_identity(work.brief, q) not in sent]
    if followed or todo:
        await _process(stage, work)
        worked = True
    return worked


def _mark(plan: Plan, gap_ids: Any) -> None:
    """Work for these gaps is dispatched (a search or a link each)."""
    for gap_id in gap_ids:
        if gap_id in plan.gaps:
            plan.gaps[gap_id].worked = True
            plan.gaps[gap_id].dispatched += 1


def _credit(plan: Plan, candidates: list[Candidate], summary: RetainSummary) -> None:
    """Documents newly retained by a gap's own search or link count for that gap."""
    for candidate in candidates:
        outcome = summary.outcomes.get(candidate.url)
        if outcome is None or not outcome.document:
            continue
        for gap_id in candidate.query.gap_ids or plan.links.get(candidate.url, ()):
            if gap_id in plan.gaps:
                kept = plan.gaps[gap_id].documents
                kept[:] = [*kept, outcome.document][-DOCUMENTS_KEPT:]


async def _statuses(
    stage: Stage, work: Stage | None, plan: Plan, latest: Assessment | None
) -> dict[str, Status]:
    """Each gap's status (``work.classify``) from what this execution can run now:
    queued work serving only resolved gaps or gaps with a disposition, queued
    searches no longer runnable (sent, or a cooling or exhausted approach) and links
    no longer pending leave the plan."""
    await release(work or stage, plan.drop_work(plan.unserved()))
    actions = set(stage.execution.get("available_actions", ()))
    full = stage.brief.mode is Mode.FULL and work is not None
    runnable: set[str] = set()
    deferred: set[str] = set()
    if plan.queries:
        if full and "search" in actions:
            assert work is not None
            ready = await unattempted(work, plan.queries, cap=False)
            keep = {query_identity(work.brief, q) for q in ready}
            plan.queries = [q for q in plan.queries if query_identity(work.brief, q) in keep]
            runnable |= {g for q in plan.queries for g in q.gap_ids}
        else:
            deferred |= {g for q in plan.queries for g in q.gap_ids}
    if plan.links:
        if full and "follow_links" in actions:
            assert work is not None
            waiting = {c.url for c in await pending(work)}
            plan.links = {u: g for u, g in plan.links.items() if u in waiting}
            runnable |= {g for gaps in plan.links.values() for g in gaps}
        else:
            deferred |= {g for gaps in plan.links.values() for g in gaps}
    children = await programme.gap_children(stage, plan) if stage.brief.programme else {}
    can_plan = bool(
        (full and actions & {"search", "follow_links"}) or "propose_investigations" in actions
    )
    values = {cid: s.search_value for cid, s in latest.states.items()} if latest else {}
    context = Context(frozenset(runnable), frozenset(deferred), children, values, can_plan)
    return classify(plan, context)


async def _fresh_links(work: Stage | None, plan: Plan, statuses: dict[str, Status]) -> bool:
    """New unread links (never offered) for a criterion with a gap still open to research."""
    if work is None or "follow_links" not in work.execution.get("available_actions", ()):
        return False
    open_ = {Status.PENDING, Status.NEEDS_PLANNING}
    criteria = {
        plan.gaps[g].criterion_id for g, s in statuses.items() if s in open_ and g in plan.gaps
    }
    if not criteria:
        return False
    return any(o.fresh for o in await offers(work, criteria=criteria))


def _gap_states(brief: Brief, plan: Plan, latest: Assessment | None) -> dict[str, CriterionState]:
    """The criteria's states as proposals are checked against them: the latest
    assessment, with the plan's open gaps for criteria not assessed yet."""
    states = dict(latest.states) if latest else {}
    for criterion in brief.criteria:
        cid = criterion.criterion_id
        gaps = tuple(g.text for g in plan.of(cid))
        if gaps and cid not in states:
            states[cid] = CriterionState(
                cid, CriterionStatus.UNANSWERED, "Not assessed yet", gaps=gaps
            )
    return states


def _open_gaps(plan: Plan) -> dict[str, list[tuple[str, str]]]:
    gaps: dict[str, list[tuple[str, str]]] = {}
    for gap in plan.gaps.values():
        gaps.setdefault(gap.criterion_id, []).append((gap.id, gap.text))
    return gaps


def _all_answered(brief: Brief, latest: Assessment | None) -> bool:
    if latest is None:
        return False
    return all(
        (s := latest.states.get(c.criterion_id)) is not None
        and s.status is CriterionStatus.ANSWERED
        and not s.stale
        for c in brief.criteria
    )


# Research ended normally: a final assessment may follow child reintegration.
REASSESSABLE = frozenset(
    {
        StopReason.MAX_ROUNDS,
        StopReason.SUFFICIENT,
        StopReason.ANSWERED,
        StopReason.RESOURCE_LIMIT,
        StopReason.AWAITING_APPROVAL,
        StopReason.AWAITING_INPUT,
        StopReason.DEFERRED,
        StopReason.BLOCKED,
        StopReason.EXHAUSTED,
    }
)


async def _reassess(stage: Stage, knowledge: Knowledge, round_no: int) -> bool:
    """Programme only: when a child of this execution changed the evidence after the
    last assessment (research ended inside the round that ran it), the assessor
    assesses coverage once more, within the research allowance and with no
    discovery. False when that does not fit, so the coverage is reported as stale."""
    if not await programme.ran_children(stage):
        return True
    previous = await knowledge.latest_assessment(stage.brief)
    evidence = await knowledge.evidence(stage.brief)
    if not evidence or (previous is not None and previous.signature == signature(evidence)):
        return True
    full, _ = await programme.refresh(stage)
    try:
        result = await assess(full, knowledge, previous)
    except (ResourceLimit, ProviderUnavailable):
        return False
    await knowledge.save_assessment(stage.run, stage.brief, round_no, result.assessment)
    return True


async def _follow(stage: Stage, plan: Plan, candidates: list[Candidate]) -> int:
    """Fetch selected links through the ordinary retention path; record each outcome."""
    if not candidates:
        return 0
    summary = await retain(stage, candidates)
    await settle(stage, candidates, summary)
    _credit(plan, candidates, summary)
    return len(candidates)


async def _process(stage: Stage, work: Stage | None = None) -> bool:
    """Extract over the research view (``work``; none when a programme owns no
    criterion) and verify over the stage's scope."""
    extracted = await extract(work) if work is not None else ExtractSummary()
    verified = await verify(stage)
    return bool(
        extracted.passages
        or extracted.skipped
        or verified.verified
        or verified.rejected
        or verified.unverifiable
    )


async def _complete(stage: Stage, knowledge: Knowledge, assessment: Assessment) -> bool:
    """Every criterion answered and current, and every required language searched."""
    if any(s.status is not CriterionStatus.ANSWERED or s.stale for s in assessment.states.values()):
        return False
    searched = await knowledge.languages_searched(stage.brief.project_id)
    return set(stage.brief.required_languages) <= searched


# --------------------------------------------------------------------------- report


async def report(stage: Stage, knowledge: Knowledge, ended: Mapping[str, Any]) -> RunOutcome:
    brief, state, ledger = stage.brief, stage.run, stage.ledger
    stop, review = StopReason(ended["stop"]), ended.get("review_reason")
    problems = await knowledge.quarantine_broken(brief.project_id)
    if problems:
        stop = StopReason.INTEGRITY_FAILURE
        review = "Integrity failure: " + "; ".join(problems[:3])
    evidence = await knowledge.evidence(brief)
    criteria = await criteria_states(knowledge, brief, evidence)
    work: Stage | None = stage
    delegated: tuple[tuple[str, str, str], ...] = ()
    children: tuple[str, ...] = ()
    coverage = ""
    blocked_reason: str | None = None
    if brief.programme is not None:
        stage, work = await programme.refresh(stage)
        delegated, children, active = await programme.report_context(stage)
        coverage = derive_coverage(criteria, children_active=active)
        if await programme.awaiting_approval(stage):
            blocked_reason = "proposal"
        if ended.get("stale"):
            coverage = "stale"  # child findings arrived after the last assessment
    unprocessed = (
        len(await stage.corpus.unextracted(work.brief, stage.excluded_documents))
        if not problems and work is not None
        else 0
    )
    searched, earlier = await knowledge.searched(brief.project_id, state.run_id)
    plan = await load_plan(stage, knowledge)
    latest = await knowledge.latest_assessment(brief)
    full, view = await views(stage)
    statuses = await _statuses(full, view if not problems else None, plan, latest)
    facts = Facts(
        stop=stop.value,
        criteria=criteria,
        searched=searched,
        earlier_searches=earlier,
        denials=await stage.corpus.denials(brief.project_id),
        unprocessed_passages=unprocessed,
        unverified_links=await knowledge.unverified_links(brief.project_id, stage.scope_keys),
        review_reason=review,
        retained_documents=len(await stage.corpus.retained_urls(brief.project_id)),
        pending_link_fetches=await pending_count(work) if work is not None else 0,
        coverage=coverage,
        delegated=delegated,
        children=children,
        outstanding=outstanding(plan, statuses, brief),
        planning=_planning_lines(plan, state.run_id)
        + (await programme.proposal_lines(stage) if brief.programme else ()),
    )
    written = await write(stage, evidence, facts)
    counts = await knowledge.run_counts(state)
    outcome = RunOutcome(
        run_id=state.run_id,
        mode=brief.mode,
        stop=stop,
        criteria=criteria,
        report=written.kind,
        report_markdown=written.markdown,
        rounds=int(ended["rounds"]),
        searches=ledger.totals.searches,
        fetches=ledger.totals.fetches,
        documents=counts.documents,
        verified_links=counts.verified_links,
        dispatches=ledger.totals.model_dispatches + ledger.totals.searches,
        model_dispatches=ledger.totals.model_dispatches,
        rejected_statements=written.rejected,
        unprocessed_passages=facts.unprocessed_passages,
        unverified_links=facts.unverified_links,
        spend_usd=ledger.totals.spent,
        charged_exposure_usd=ledger.totals.charged,
        searched_languages=counts.languages,
        review_reason=review,
        coverage=coverage or derive_coverage(criteria),
        blocked_reason=blocked_reason,
        summary_markdown=written.summary,
    )
    lines = [*_run_lines(outcome), *(f"Report synthesis: {n}" for n in written.notes)]
    outcome = replace(outcome, dossier_markdown=render_dossier(brief, facts, lines))
    await stage.repo.finish(state, stop.value, to_json(outcome), ledger.active_seconds)
    return outcome


def _planning_lines(plan: Plan, run_id: uuid.UUID) -> tuple[str, ...]:
    """Dossier lines: each planning in the plan's log, and the gaps without work."""
    lines = []
    for entry in plan.log:
        if "held" in entry:
            lines.append(
                f"Carried from the earlier execution: {len(entry['held'])} queued search(es) "
                "held back (their approach was unproductive when last tried)"
            )
            continue
        parts = [
            f"{entry.get(k, 0)} {k}" for k in ("queries", "links", "dispositions") if entry.get(k)
        ]
        line = f"Round {entry['round']}: planned {entry['gaps']} gap(s)" + (
            "; " + ", ".join(parts) if parts else ""
        )
        if entry.get("limitations"):
            line += f"; {entry['limitations']} gap(s) left without work (planning limitation)"
        if entry.get("unusable"):
            line += "; the planner's reply was unusable"
        if entry.get("divisions"):
            line += f"; {entry['divisions']} gap(s) divided into narrower ones"
        lines.append(line)
    for gap in plan.gaps.values():
        if gap.attempts or gap.dispatched:
            lines.append(
                f"Gap {gap.id} ({gap.criterion_id}): planned {gap.attempts} time(s) without "
                f"progress (limit {gap.limit}); {gap.dispatched} search(es) or link(s) sent; "
                f"{len(gap.documents)} document(s) retained by its own work; {gap.evidence} "
                f"verified evidence from them, {gap.cited} used by the assessment"
            )
    lines += [f"Resolved gap {r['id']} ({r['criterion_id']}): {r['text']}" for r in plan.resolved]
    return tuple(lines)


def _run_lines(outcome: RunOutcome) -> list[str]:
    return [
        f"Run: {outcome.run_id} ({outcome.mode.value})",
        f"Research stopped: {outcome.stop.value} after {outcome.rounds} round(s)",
        f"Coverage: {outcome.coverage}",
        f"Report: {outcome.report.value}; rejected statements {outcome.rejected_statements}",
        f"Spend: ${outcome.spend_usd} reported + ${outcome.charged_exposure_usd} charged "
        "for unknown usage",
        f"Model calls {outcome.model_dispatches}, searches {outcome.searches}, "
        f"fetches {outcome.fetches}",
        f"Documents {outcome.documents}, verified links {outcome.verified_links}",
        *([f"Review required: {outcome.review_reason}"] if outcome.review_reason else []),
    ]


async def criteria_states(
    knowledge: Knowledge, brief: Brief, evidence: list[EvidenceItem]
) -> dict[str, CriterionState]:
    """The latest assessment, marked stale where the corpus has changed since."""
    latest = await knowledge.latest_assessment(brief)
    current = signature(evidence)
    states: dict[str, CriterionState] = {}
    for criterion in brief.criteria:
        cid = criterion.criterion_id
        if latest and cid in latest.states:
            state = latest.states[cid]
            states[cid] = replace(state, stale=True) if latest.signature != current else state
        elif evidence:
            states[cid] = CriterionState(cid, CriterionStatus.UNANSWERED, NOT_ASSESSED, stale=True)
        else:
            states[cid] = CriterionState(cid, CriterionStatus.UNANSWERED, "No verified evidence")
    return states
