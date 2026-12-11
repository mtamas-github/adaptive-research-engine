"""The research loop (plan §4.4).

``run`` opens or resumes a run, researches within the brief's mode, saves how
research ended, checks integrity, reloads the corpus and writes the report.
Each round: process retained work, acquire (full mode only: known URLs, links the
assessor selected, search), assess when the verified evidence changed, save the
round, stop when answered or nothing is left. Selected links not yet fetched are
work: a round that fetches any has done something, so the run does not stop while
feasible link work remains (``pipeline.follow``).
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, replace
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
    Query,
    known_candidates,
    required_language_queries,
    search,
    unattempted,
)
from research_engine.pipeline.errors import IntegrityViolation, ProviderUnavailable, ResourceLimit
from research_engine.pipeline.extract import ExtractSummary, extract
from research_engine.pipeline.follow import pending, pending_count, settle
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
from research_engine.pipeline.plan import plan
from research_engine.pipeline.policy import policy_digest
from research_engine.pipeline.repository import Repository, Scope
from research_engine.pipeline.retain import retain
from research_engine.pipeline.stage import Stage
from research_engine.pipeline.verify import verify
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


async def run(
    brief: Brief,
    deps: Deps,
    *,
    run_id: uuid.UUID | None = None,
    scope: Scope | None = None,
) -> RunOutcome:
    """Run or resume one factual investigation.

    - ``run_id=None`` starts a new run from the project's admissible knowledge.
    - An existing ``run_id`` resumes it; the brief fingerprint (including the mode)
      must match, otherwise ``ConfigError``. A finished run returns its stored
      outcome without any dispatch.
    - A ``scope`` runs one attempt of a strategic task inside the strategic run; the
      same scope resumes it (``Repository`` explains where its state is kept).
    - The research outcome is persisted before the writer runs; the report is written
      from the reloaded corpus. Only an integrity failure sets a review reason.
    """
    repo = Repository(deps.db)
    state = await repo.open(brief, run_id, scope=scope)
    if state.outcome is not None:
        return save_files(from_json(state.outcome), deps.artifact_dir)
    ledger = Ledger(brief.limits, totals=state.totals, active_seconds=state.active_seconds)
    prompts = deps.prompts
    if brief.programme is not None:  # programme runs only; simple runs are unchanged
        addendum = PROGRAMME_ADDENDUM
        if brief.programme.decomposition == "propose":
            addendum += "\n\n" + PROPOSALS_ADDENDUM
        prompts = {**prompts, "assessor": prompts["assessor"] + "\n\n" + addendum}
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


PROGRAMME_ADDENDUM = (PROMPTS / "assessor_programme.txt").read_text()
PROPOSALS_ADDENDUM = (PROMPTS / "assessor_proposals.txt").read_text()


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
        queries = [_query(q) for q in run_state.carried_queries]
        if brief.mode is Mode.FULL and round_no == 0:
            # A continuation also keeps what the previous run proposed last; queries
            # already sent are dropped when the round chooses (``unattempted``).
            earlier = [_query(q) for q in await stage.repo.previous_carried(run_state)]
            _, view = await programme.refresh(stage) if brief.programme else (stage, stage)
            queries = (await plan(view) if view is not None else []) + earlier
        while round_no < brief.limits.max_rounds:
            round_no += 1
            stop, queries = await _round(stage, knowledge, round_no, queries)
            if stop is StopReason.NO_USEFUL_ACTION:
                # Nothing left to do: say "sufficient" when that is why.
                latest = await knowledge.latest_assessment(brief)
                if latest and await _sufficient(stage, knowledge, latest, None):
                    stop = StopReason.SUFFICIENT
                return stop, round_no - 1, None
            if stop is not None:
                return stop, round_no, None
        return StopReason.MAX_ROUNDS, round_no, None
    except ResourceLimit:
        return StopReason.RESOURCE_LIMIT, round_no, None
    except ProviderUnavailable:
        return StopReason.PROVIDER_UNAVAILABLE, round_no, None
    except IntegrityViolation as breach:
        return StopReason.INTEGRITY_FAILURE, round_no, f"Integrity failure: {breach}"


async def _round(
    stage: Stage, knowledge: Knowledge, round_no: int, queries: list[Query]
) -> tuple[StopReason | None, list[Query]]:
    brief = stage.brief
    # A programme researches only the criteria it still owns (``work``, None when all
    # are taken over by open children) and assesses all of them (``stage``).
    stage, work = await programme.refresh(stage) if brief.programme else (stage, stage)
    worked = await _process(stage, work)
    if brief.programme is not None:
        worked = await programme.reintegrate(stage) or worked
    previous = await knowledge.latest_assessment(brief)
    if brief.mode is Mode.FULL and work is not None:
        if work is not stage:
            queries = programme.owned_queries(queries, work)
        known = await known_candidates(work)
        if known:
            await retain(work, known)
            await _process(stage, work)
            worked = True
        states = {cid: s.status for cid, s in previous.states.items()} if previous else {}
        values = {cid: s.search_value for cid, s in previous.states.items()} if previous else {}
        todo = await unattempted(
            work, queries + required_language_queries(work.brief), states, values
        )
        slots, links = brief.limits.documents_per_round, await pending(work)
        # Scheduling, not a quota: with searches to run, selected links start with half
        # the round's documents, and any slot search leaves unused goes back to links.
        first = links[: slots // 2 if todo else slots]
        followed = await _follow(work, first)
        if todo:
            chosen = await search(work, todo, slots - len(first))
            await retain(work, chosen)
            spare = slots - len(first) - len(chosen)
            followed += await _follow(work, links[len(first) : len(first) + max(spare, 0)])
        if followed or todo:
            await _process(stage, work)
            worked = True
    evidence = await knowledge.evidence(brief)
    changed = bool(evidence) and (previous is None or previous.signature != signature(evidence))
    children_waiting = brief.programme is not None and await programme.runnable(stage)
    # Decomposition is decided in assessment: a propose-mode programme execution
    # assesses once even when nothing changed since an earlier execution's assessment.
    reconsider = (
        brief.programme is not None
        and brief.programme.decomposition == "propose"
        and not await knowledge.assessed_by(stage.run.run_id)
    )
    if not worked and not changed and not children_waiting and not reconsider:
        return StopReason.NO_USEFUL_ACTION, []
    carried: list[Query] = []
    answered = False
    stop: StopReason | None = None
    # Action-driven: any round that did work is assessed, so discovery can adapt even
    # before anything is verified. The run stops once a round has nothing left to do.
    if changed or worked or reconsider:
        result = await assess(stage, knowledge, previous)
        await knowledge.save_assessment(stage.run, brief, round_no, result.assessment)
        carried = result.next_queries if brief.mode is Mode.FULL else []
        answered = await _complete(stage, knowledge, result.assessment)
        if not answered and await _sufficient(stage, knowledge, result.assessment, round_no):
            stop = StopReason.SUFFICIENT
        accepted = (
            await programme.consider(stage, result.proposals, result.assessment.states, round_no)
            if result.proposals
            else 0
        )
        if brief.programme is not None and brief.programme.decomposition == "propose":
            await programme.record_decomposition(stage, result, accepted, round_no)
        if accepted:
            # A person decides on the proposals before more is spent (§7).
            answered, stop = False, StopReason.CHILDREN_PROPOSED
    await stage.repo.save_round(
        stage.run, round_no, [asdict(q) for q in carried], stage.ledger.active_seconds
    )
    if brief.programme is not None and not answered and stop is None:
        # After the round is saved, so a crash during a child resumes after it (§6.3).
        await programme.investigate(stage)
    return (StopReason.ANSWERED if answered else stop), carried


# Research ended normally: a final assessment may follow child reintegration.
REASSESSABLE = frozenset(
    {
        StopReason.MAX_ROUNDS,
        StopReason.NO_USEFUL_ACTION,
        StopReason.SUFFICIENT,
        StopReason.ANSWERED,
        StopReason.RESOURCE_LIMIT,
    }
)


async def _reassess(stage: Stage, knowledge: Knowledge, round_no: int) -> bool:
    """Programme only: when a child of this execution changed the evidence after the
    last assessment, the existing assessor assesses coverage once more, within the
    research allowance and with no discovery. False when that does not fit, so the
    coverage is reported as stale."""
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


async def _follow(stage: Stage, candidates: list[Candidate]) -> int:
    """Fetch selected links through the ordinary retention path; record each outcome."""
    if not candidates:
        return 0
    summary = await retain(stage, candidates)
    await settle(stage, candidates, summary)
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


SUFFICIENT_FROM_ROUND = 3  # never in the first two rounds


async def _sufficient(
    stage: Stage, knowledge: Knowledge, assessment: Assessment, round_no: int | None
) -> bool:
    """Every criterion answered (to the brief's depth) or with no further search value,
    and no selected link, unextracted passage or unverified link left to process.
    ``round_no`` None: the run has nothing left to do, so no early-round guard."""
    early = round_no is not None and round_no < SUFFICIENT_FROM_ROUND
    if early or stage.brief.mode is not Mode.FULL:
        return False
    if stage.brief.programme is not None and await programme.active(stage):
        return False  # a child still running or eligible: never sufficient
    if any(
        s.stale or (s.status is not CriterionStatus.ANSWERED and s.search_value != "none")
        for s in assessment.states.values()
    ):
        return False
    if await _unprocessed(stage):
        return False
    return not await knowledge.unverified_links(stage.brief.project_id, stage.scope_keys)


async def _unprocessed(stage: Stage) -> int:
    """Selected links and passages the run still owns (a programme: its research view)."""
    work: Stage | None = stage
    if stage.brief.programme is not None:
        stage, work = await programme.refresh(stage)
    if work is None:
        return 0
    return await pending_count(work) + len(
        await stage.corpus.unextracted(work.brief, stage.excluded_documents)
    )


def _query(value: Mapping[str, Any]) -> Query:
    return Query(
        value["text"], value["language"], tuple(value["criterion_ids"]), value.get("intent")
    )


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
        decomposition=await programme.decomposition_lines(stage) if brief.programme else (),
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
