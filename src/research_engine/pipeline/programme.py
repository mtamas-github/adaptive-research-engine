"""Programme executions: child investigations run as ordinary pipeline runs, one at a
time and one level deep, inside a round of their programme; their verified findings
are reintegrated into the programme after every child execution.

Design: docs/hierarchical-investigations-assessment.md §3 (ownership), §4
(reuse, reintegration, isolation) and §6 (allocation, durable transitions T1–T3,
guards, invariants I1–I10). There is no separate scheduler: the programme's own
round loop calls ``investigate`` at the start of every round, before any planning or
discovery of its own, so authorised children are never pre-empted by newly proposed
work and the programme's own research cannot spend their allocation first.

- **Ownership:** a child owns its question and criteria. ``takes_over`` parent
  criteria are not researched by the programme while that child is open; the
  research stages work on a view of the brief without them (``refresh``).
- **Isolation:** the programme's stage is ``isolated``: verification, selected links
  and search allocation are limited to its own criteria (``Stage.scope_keys``).
  Documents retrieved by its children are left to reintegration.
- **Reintegration:** for each programme criterion a child contributes to, the
  follow-up machinery is used in reverse: documents with verified evidence for the
  contributing child criteria are extracted for that programme criterion, and the
  child's verified claims are offered for reuse as they are. ``extracted_for`` makes
  it incremental and idempotent.
- **Money:** a child's allocation is admitted on the programme's ledger as one open
  exposure (``Kind.CHILD``) and closed by rebuilding totals from rows, which include
  the child run's (``Repository.totals``), so nothing is counted twice.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import ROUND_FLOOR, Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import func, select

from research_engine.db.models import (
    AcquisitionDocument,
    ResearchRun,
    ResearchTask,
    UsageRecord,
)
from research_engine.db.session import Database
from research_engine.pipeline.approaches import line
from research_engine.pipeline.brief import Brief, Criterion, Limits, Mode
from research_engine.pipeline.caller import canonical
from research_engine.pipeline.corpus import criterion_key
from research_engine.pipeline.discovery import Query
from research_engine.pipeline.errors import ConfigError
from research_engine.pipeline.extract import extract, reoffer
from research_engine.pipeline.investigations import (
    OPEN,
    children,
    create_proposal,
    find,
    investigation_key,
    programme_key,
    transition,
)
from research_engine.pipeline.knowledge import Knowledge
from research_engine.pipeline.ledger import CENT_FRACTION, Bound, Kind, Purpose
from research_engine.pipeline.outcome import CriterionState, CriterionStatus
from research_engine.pipeline.outcomes import History
from research_engine.pipeline.outcomes import load as load_history
from research_engine.pipeline.schemas import ProposedInvestigation
from research_engine.pipeline.stage import Stage
from research_engine.pipeline.verify import verify
from research_engine.pipeline.work import Plan

# Each allocation leaves this share free in the programme's research allowance for
# reintegrating the child's findings (§6.2).
REINTEGRATION_FACTOR = Decimal("1.15")
REINTEGRATION_DISPATCHES = 4
# Below these, a child is not started; it stays eligible and is reported as work left.
MIN_USD = Decimal("0.05")
MIN_DISPATCHES = 10
MIN_SECONDS = 60.0


@dataclass(frozen=True)
class Child:
    task_id: uuid.UUID
    status: str
    record: Mapping[str, Any]

    @property
    def question(self) -> str:
        return str(self.record.get("question", ""))

    @property
    def keys(self) -> set[str]:
        return {v["key"] for v in (self.record.get("criteria") or {}).values()}

    @property
    def proposal(self) -> bool:
        return self.status == "blocked" and self.record.get("blocked_reason") == "proposal"

    @property
    def open(self) -> bool:
        """Holds research responsibility: open, and not a proposal awaiting a person."""
        return self.status in OPEN and not self.proposal

    @property
    def authorisation(self) -> int | None:
        """Index of the first unconsumed authorisation, if any."""
        for i, item in enumerate(self.record.get("authorisations") or []):
            if not item.get("run_id"):
                return i
        return None

    @property
    def runs(self) -> list[str]:
        return [e["run_id"] for e in self.record.get("executions") or [] if e.get("run_id")]


@dataclass(frozen=True)
class Allocation:
    usd: Decimal
    seconds: float
    model_dispatches: int
    report_dispatches: int
    searches: int
    fetches: int
    rounds: int

    def wire(self) -> dict[str, Any]:
        return {
            "usd": str(self.usd),
            "seconds": self.seconds,
            "model_dispatches": self.model_dispatches,
            "report_dispatches": self.report_dispatches,
            "searches": self.searches,
            "fetches": self.fetches,
            "rounds": self.rounds,
        }

    @classmethod
    def from_wire(cls, value: Mapping[str, Any]) -> Allocation:
        return cls(
            Decimal(value["usd"]),
            float(value["seconds"]),
            int(value["model_dispatches"]),
            int(value["report_dispatches"]),
            int(value["searches"]),
            int(value["fetches"]),
            int(value["rounds"]),
        )

    @property
    def bound(self) -> Bound:
        return Bound(self.usd, self.seconds)


# --------------------------------------------------------------------------- state


async def load(stage: Stage) -> tuple[uuid.UUID | None, list[Child]]:
    async with stage.corpus.db.transaction() as session:
        task = await find(session, stage.brief.project_id, programme_key(stage.brief))
        if task is None:
            return None, []
        rows = await children(session, task)
        return task.id, [Child(r.id, r.status, dict(r.provenance)) for r in rows]


async def _run_settings(stage: Stage) -> dict[str, Any]:
    async with stage.corpus.db.transaction() as session:
        row = await session.get(ResearchRun, stage.run.run_id)
        return dict(row.settings) if row is not None else {}


def taken_over(kids: list[Child]) -> set[str]:
    return {k for c in kids if c.open for k in c.record.get("takes_over") or ()}


async def refresh(stage: Stage) -> tuple[Stage, Stage | None]:
    """The programme stage with its children's context, and the research view: the
    same stage over the criteria the programme still owns (None when every criterion
    is taken over by an open child, so the programme does no discovery)."""
    _, kids = await load(stage)
    taken = taken_over(kids)
    run_ids = {uuid.UUID(r) for c in kids for r in c.runs}
    excluded: set[uuid.UUID] = set()
    if run_ids:
        async with stage.corpus.db.transaction() as session:
            docs = await session.execute(
                select(AcquisitionDocument.id, AcquisitionDocument.provenance["run_id"]).where(
                    AcquisitionDocument.project_id == stage.brief.project_id
                )
            )
            excluded = {d for d, r in docs if r and uuid.UUID(str(r)) in run_ids}
    by_key = {criterion_key(c): c.criterion_id for c in stage.brief.criteria}
    settings = await _run_settings(stage)
    done = {d["task"] for d in settings.get("children_done") or []}
    research = await research_summaries(
        stage, await load_history(stage.corpus.db, stage.brief.project_id), kids
    )
    context = tuple(
        {
            "ref": f"I{n}",
            "task": str(c.task_id),
            "question": c.question,
            "criteria": [v["text"] for v in (c.record.get("criteria") or {}).values()],
            "state": child_state(c, done),
            **({"blocked_reason": c.record.get("blocked_reason")} if c.status == "blocked" else {}),
            "coverage": c.record.get("coverage", "not_assessed"),
            "takes_over": sorted(
                by_key[k] for k in c.record.get("takes_over") or () if k in by_key and c.open
            ),
            "contributes_to": sorted(
                by_key[k] for k in c.record.get("contributes_to") or () if k in by_key
            ),
            **({"research": research[str(c.task_id)]} if str(c.task_id) in research else {}),
        }
        for n, c in enumerate(kids, 1)
    )
    programme = stage.brief.programme
    propose = programme is not None and programme.decomposition == "propose"
    full = replace(
        stage,
        isolated=True,
        excluded_documents=frozenset(excluded),
        investigations=context,
        execution=execution_context(stage, kids, settings, done, owns=len(taken) < len(by_key)),
        rejected_proposals=await rejected(stage) if propose else (),
    )
    active = tuple(c for c in stage.brief.criteria if criterion_key(c) not in taken)
    if not active:
        return full, None
    if len(active) == len(stage.brief.criteria):
        return full, full
    return full, replace(full, brief=replace(stage.brief, criteria=active, programme=None))


CHILD_SEARCHES = 15  # a child's searches shown to its programme's planner
CHILD_CHARS = 4_000  # what one child's research may take in the planner request
CHILD_MIN_SEARCHES = 5  # its newest searches, kept ahead of what it could not establish
ANSWER_CHARS, GAP_CHARS, GAPS = 300, 200, 3


async def research_summaries(
    stage: Stage, history: History, kids: list[Child]
) -> dict[str, dict[str, Any]]:
    """For each child that has run, by task id: what it searched (newest first, with
    outcomes) and, per criterion (``criterion``: its number in the child's criteria),
    what it established and could not establish, within ``CHILD_CHARS``
    (``trim_research``). The programme's planner reads it so that it neither repeats
    the child's research nor plans as if the child had not run."""
    ran = [c for c in kids if c.runs]
    if not ran:
        return {}
    keys = frozenset(k for c in ran for k in c.keys)
    states = await Knowledge(stage.corpus.db).latest_states(stage.brief.project_id, keys)
    result: dict[str, dict[str, Any]] = {}
    for child in ran:
        runs = {uuid.UUID(r) for r in child.runs}
        records = sorted(
            (r for r in history.searches if r.run_id in runs), key=lambda r: r.at, reverse=True
        )
        searched = [line(history, r, None) for r in records]
        criteria = []
        for n, value in enumerate((child.record.get("criteria") or {}).values(), 1):
            state = states.get(value["key"])
            row: dict[str, Any] = {"criterion": n}
            if state is None:
                row["state"] = "not_assessed"
            else:
                row["state"] = state.status.value
                row["established"] = state.answer[:ANSWER_CHARS]
                row["not_established"] = [g[:GAP_CHARS] for g in state.gaps[:GAPS]]
            criteria.append(row)
        summary: dict[str, Any] = {"searched": searched[:CHILD_SEARCHES], "criteria": criteria}
        if len(searched) > CHILD_SEARCHES:
            summary["searches_omitted"] = len(searched) - CHILD_SEARCHES
        result[str(child.task_id)] = trim_research(summary, CHILD_CHARS)
    return result


def trim_research(research: Mapping[str, Any], budget: int) -> dict[str, Any]:
    """A child's research within ``budget`` characters where it can be: its oldest
    searches beyond the newest ``CHILD_MIN_SEARCHES`` go first, then what it could
    not establish (from the criterion listing most), then its remaining searches.
    Its criteria's states and what they established are always kept. What is left
    out is counted."""
    value: dict[str, Any] = {
        **research,
        "searched": list(research.get("searched", [])),
        "criteria": [
            {
                **c,
                **(
                    {"not_established": list(c["not_established"])}
                    if "not_established" in c
                    else {}
                ),
            }
            for c in research.get("criteria", [])
        ],
    }
    searched, criteria = value["searched"], value["criteria"]

    def over() -> bool:
        return len(canonical(value)) > budget

    def drop_search() -> None:
        searched.pop()
        value["searches_omitted"] = value.get("searches_omitted", 0) + 1

    while over() and len(searched) > CHILD_MIN_SEARCHES:
        drop_search()
    while over() and any(c.get("not_established") for c in criteria):
        max(criteria, key=lambda c: len(c.get("not_established", ()))).get(
            "not_established", []
        ).pop()
        value["not_established_omitted"] = value.get("not_established_omitted", 0) + 1
    while over() and searched:
        drop_search()
    return value


async def affected_criteria(stage: Stage) -> set[str]:
    """Programme criteria (ids) the children that ran in this execution inform: those
    they take over or contribute to."""
    done = {d["task"] for d in (await _run_settings(stage)).get("children_done") or []}
    if not done:
        return set()
    _, kids = await load(stage)
    by_key = {criterion_key(c): c.criterion_id for c in stage.brief.criteria}
    keys = {
        k
        for c in kids
        if str(c.task_id) in done
        for k in [*(c.record.get("takes_over") or ()), *(c.record.get("contributes_to") or ())]
    }
    return {by_key[k] for k in keys if k in by_key}


def child_state(child: Child, done: set[str]) -> str:
    """What a child is doing, for the assessor: only "running" and "authorised"
    children research during this execution; every other state needs a person."""
    if child.status == "running":
        return "running"
    if child.proposal:
        return "proposal_awaiting_decision"
    if child.status in {"deferred", "blocked"}:
        return child.status
    if child.status in {"pending", "failed"}:
        if str(child.task_id) in done:
            return "ran_in_this_execution"
        if child.authorisation is not None:
            return "authorised"
        return "awaiting_authorisation" + ("_after_failure" if child.status == "failed" else "")
    return "closed"


def execution_context(
    stage: Stage,
    kids: list[Child],
    settings: Mapping[str, Any],
    done: set[str],
    *,
    owns: bool,
) -> dict[str, Any]:
    """What this execution can do now, kept apart from what further research is
    worth: the planner's request, and the loop's gap statuses (work this execution
    can run, or only a later one). Deterministic, from the brief, the ledger and the
    run's settings."""
    brief, totals, limits = stage.brief, stage.ledger.totals, stage.brief.limits
    full = brief.mode is Mode.FULL
    unavailable: dict[str, str] = {}
    available = ["assess", "process_retained_documents"]

    def offer(action: str, ok: bool, reason: str) -> None:
        if ok:
            available.append(action)
        else:
            unavailable[action] = reason

    mode_reason = f"this execution runs in {brief.mode.value} mode: no web searching or fetching"
    left = {
        "searches": limits.max_searches - totals.searches,
        "fetches": limits.max_fetches - totals.fetches,
    }
    if not full:
        for action in ("search", "fetch", "follow_links"):
            unavailable[action] = mode_reason
    else:
        offer(
            "search",
            owns and left["searches"] > 0,
            "every criterion is held by an open child" if not owns else "no searches left",
        )
        offer("fetch", left["fetches"] > 0, "no fetches left")
        offer(
            "follow_links",
            left["fetches"] > 0 and limits.max_link_depth > 0,
            "no fetches left or link following is off",
        )
    runnable = [c for c in kids if child_state(c, done) == "authorised"]
    offer(
        "run_authorised_children",
        bool(runnable),
        "no child holds an unused authorisation (only a person authorises a child run)",
    )
    context: dict[str, Any] = {
        "mode": brief.mode.value,
        "available_actions": available,
        "unavailable_actions": unavailable,
        **({"searches_left": left["searches"], "fetches_left": left["fetches"]} if full else {}),
    }
    programme = brief.programme
    if programme is not None and programme.decomposition == "propose":
        accepted = len(settings.get("proposals_accepted") or [])
        remaining = max(programme.max_proposals - accepted, 0)
        offer("propose_investigations", remaining > 0, "the proposal limit is reached")
        context["proposals"] = {
            "permitted": programme.max_proposals,
            "accepted_in_this_execution": accepted,
            "remaining": remaining,
        }
    return context


def owned_queries(queries: list[Query], view: Stage) -> list[Query]:
    """Queries serving only criteria the programme no longer owns are dropped."""
    ids = {c.criterion_id for c in view.brief.criteria}
    kept = []
    for query in queries:
        if query.criterion_ids and not set(query.criterion_ids) & ids:
            continue
        kept.append(replace(query, criterion_ids=tuple(i for i in query.criterion_ids if i in ids)))
    return kept


async def eligible(stage: Stage) -> list[Child]:
    """Children that may run in this execution: pending (or failed), with an
    unconsumed authorisation, and not yet run in this programme execution."""
    _, kids = await load(stage)
    done = {d["task"] for d in (await _run_settings(stage)).get("children_done") or []}
    return [
        c
        for c in kids
        if c.status in {"pending", "failed"}
        and c.authorisation is not None
        and str(c.task_id) not in done
    ]


async def ran_children(stage: Stage) -> bool:
    """A child ran in this programme execution."""
    return bool((await _run_settings(stage)).get("children_done"))


async def awaiting_approval(stage: Stage) -> bool:
    _, kids = await load(stage)
    return any(c.proposal for c in kids)


async def active(stage: Stage) -> bool:
    """A child is running or eligible to run: the programme is not yet sufficient."""
    _, kids = await load(stage)
    return any(c.status == "running" for c in kids) or bool(await eligible(stage))


# --------------------------------------------------------------------------- allocation


def allocate(stage: Stage, child: Child) -> Allocation | None:
    """§6.2: at most the authorised amount and what the programme's research share
    has left after keeping 15 % for reintegration; never the report reserve or the
    report dispatch allowance. None when the child would get less than it needs."""
    limits, ledger = stage.brief.limits, stage.ledger
    totals = ledger.totals
    share = 1 - limits.report_reserve_fraction
    index = child.authorisation
    if index is None:
        return None
    authorised = Decimal(str(child.record["authorisations"][index]["usd"]))
    remaining = limits.max_usd * share - totals.spent - ledger.exposure
    usd = min(authorised, remaining / REINTEGRATION_FACTOR).quantize(
        CENT_FRACTION, rounding=ROUND_FLOOR
    )
    seconds = (
        limits.max_active_seconds * float(share) - ledger.active_seconds - totals.child_seconds
    ) / float(REINTEGRATION_FACTOR)
    dispatches = (
        limits.max_model_dispatches
        - limits.report_dispatches
        - totals.model_dispatches
        - REINTEGRATION_DISPATCHES
    )
    searches = limits.max_searches - totals.searches
    fetches = limits.max_fetches - totals.fetches
    if usd < MIN_USD or seconds < MIN_SECONDS or dispatches < MIN_DISPATCHES:
        return None
    if searches < 1 or fetches < 1:
        return None
    rounds = min(limits.max_rounds, int(child.record.get("max_rounds") or limits.max_rounds))
    return Allocation(
        usd=usd,
        seconds=round(seconds, 3),
        model_dispatches=dispatches,
        report_dispatches=min(limits.report_dispatches, max(2, dispatches // 4)),
        searches=searches,
        fetches=fetches,
        rounds=rounds,
    )


def child_brief(parent: Brief, record: Mapping[str, Any], allocation: Allocation) -> Brief:
    """Derived in code from the programme brief, the child's record and the admitted
    allocation; re-derived on recovery and checked against the saved fingerprint."""
    limits = parent.limits
    criteria = sorted((record.get("criteria") or {}).items(), key=lambda i: (len(i[0]), i[0]))
    return Brief(
        project_id=parent.project_id,
        question=str(record["question"]),
        criteria=tuple(
            Criterion(cid, v["text"], tuple(sorted(v.get("parents") or ()))) for cid, v in criteria
        ),
        required_languages=parent.required_languages,
        jurisdiction=parent.jurisdiction,
        source_policy=parent.source_policy,
        limits=Limits(
            max_usd=allocation.usd,
            max_active_seconds=allocation.seconds,
            max_rounds=allocation.rounds,
            max_model_dispatches=allocation.model_dispatches,
            max_searches=allocation.searches,
            max_fetches=allocation.fetches,
            report_reserve_fraction=limits.report_reserve_fraction,
            report_dispatches=allocation.report_dispatches,
            queries_per_round=limits.queries_per_round,
            documents_per_round=limits.documents_per_round,
            max_link_depth=limits.max_link_depth,
        ),
        mode=Mode.FULL,
    )


# --------------------------------------------------------------------------- execution


def _now() -> str:
    return datetime.now(UTC).isoformat()


async def investigate(stage: Stage) -> int:
    """Run each eligible child once, one at a time, reintegrating after each.
    Returns how many children ran."""
    ran = 0
    for child in await eligible(stage):
        allocation = allocate(stage, child)
        if allocation is None:
            continue
        current = await admit(stage, child, allocation)
        await complete(stage, current)
        ran += 1
    return ran


async def admit(stage: Stage, child: Child, allocation: Allocation) -> dict[str, Any]:
    """T1, one transaction before anything is dispatched: the programme run waits
    with the child's identity, frozen brief fingerprint and allocation; the child's
    authorisation is consumed by its new run id. A cancelled programme admits
    nothing (``RunCancelled``); the programme run is locked before the task."""
    stage.ledger.admit(Kind.CHILD, allocation.bound, Purpose.RESEARCH)
    run_id = uuid.uuid4()
    async with stage.corpus.db.transaction() as session:
        parent = await stage.repo.lock(session, stage.run)
        task = await session.get(ResearchTask, child.task_id, with_for_update=True)
        if task is None:
            raise ConfigError("The child investigation disappeared")
        fresh = Child(task.id, task.status, dict(task.provenance))
        index = fresh.authorisation
        if index is None or task.status not in {"pending", "failed"}:
            raise ConfigError(f"Investigation {task.id} is no longer authorised to run")
        brief = child_brief(stage.brief, task.provenance, allocation)
        authorisations = list(task.provenance["authorisations"])
        authorisations[index] = {
            **authorisations[index],
            "run_id": str(run_id),
            "consumed_at": _now(),
        }
        transition(task, "running")
        task.attempt_count += 1
        task.provenance = {
            **task.provenance,
            "authorisations": authorisations,
            "executions": [
                *task.provenance.get("executions", []),
                {
                    "run_id": str(run_id),
                    "programme_run": str(parent.id),
                    "allocation": allocation.wire(),
                    "started_at": _now(),
                },
            ],
        }
        current = {
            "task": str(task.id),
            "run_id": str(run_id),
            "fingerprint": brief.fingerprint(),
            "allocation": allocation.wire(),
        }
        stage.ledger.pause()
        parent.status, parent.active_started_at = "waiting", None
        parent.active_seconds = stage.ledger.active_seconds
        parent.settings = {**parent.settings, "current_child": current}
    return current


async def complete(stage: Stage, current: Mapping[str, Any]) -> None:
    """T2 (the child run, opened or resumed by its saved id), then T3: the programme
    run resumes, its totals rebuilt from rows, and the child's findings reintegrated."""
    allocation = Allocation.from_wire(current["allocation"])
    run_id = uuid.UUID(current["run_id"])
    async with stage.corpus.db.transaction() as session:
        task = await session.get(ResearchTask, uuid.UUID(current["task"]))
        child_run = await session.get(ResearchRun, run_id)
        record = dict(task.provenance) if task is not None else None
        ended = child_run is not None and child_run.status in {"cancelled", "failed"}
    if record is None:
        raise ConfigError(f"Child investigation {current['task']} disappeared")
    brief = child_brief(stage.brief, record, allocation)
    if brief.fingerprint() != current["fingerprint"]:
        raise ConfigError(f"Child run {run_id} no longer matches its saved brief")
    outcome = None
    if not ended:
        if stage.runner is None:
            raise ConfigError("This stage cannot run child investigations")
        outcome = await stage.runner(brief, run_id)
    await close(stage, current, outcome)
    stage.ledger.absorb(allocation.bound, await stage.repo.totals(stage.run))
    stage.ledger.resume()
    await reintegrate(stage)


async def close(stage: Stage, current: Mapping[str, Any], outcome: Any) -> None:
    """T3, one transaction: the child's execution is recorded on the programme run,
    which stops waiting. A child run that was cancelled or failed leaves its task
    ``failed``; it is never rerun without a new authorisation. A programme cancelled
    meanwhile stays cancelled (``RunCancelled``): cancelling settled its child."""
    async with stage.corpus.db.transaction() as session:
        parent = await stage.repo.lock(session, stage.run)
        task = await session.get(ResearchTask, uuid.UUID(current["task"]), with_for_update=True)
        assert task is not None
        if task.status == "running":  # the child run was cancelled or failed
            transition(task, "failed")
        done = {
            "task": current["task"],
            "run_id": current["run_id"],
            "stop": getattr(getattr(outcome, "stop", None), "value", "cancelled"),
            "coverage": getattr(outcome, "coverage", task.provenance.get("coverage")),
        }
        settings = {k: v for k, v in parent.settings.items() if k != "current_child"}
        parent.settings = {**settings, "children_done": [*settings.get("children_done", []), done]}
        parent.status, parent.active_started_at = "running", datetime.now(UTC)


async def recover(stage: Stage) -> None:
    """A programme run resumed while waiting: finish its child (T2/T3)."""
    current = stage.run.current_child
    if not current:
        return
    stage.ledger.reopen(Allocation.from_wire(current["allocation"]).bound)
    stage.ledger.pause()
    await complete(stage, current)


# --------------------------------------------------------------------------- reintegration


async def reintegrate(stage: Stage) -> bool:
    """§4.2: for each programme criterion that children contribute to, extract the
    documents holding their verified evidence for that criterion, reusing their
    verified claims as they are; then verify any new claims. Idempotent."""
    _, kids = await load(stage)
    sources: dict[str, set[str]] = {}
    for child in kids:
        for value in (child.record.get("criteria") or {}).values():
            for parent_key in value.get("parents") or ():
                sources.setdefault(parent_key, set()).add(value["key"])
    if not sources:
        return False
    worked = False
    for criterion in stage.brief.criteria:
        keys = sources.get(criterion_key(criterion))
        if not keys:
            continue
        view = replace(
            stage.brief,
            criteria=(Criterion(criterion.criterion_id, criterion.text, tuple(sorted(keys))),),
            programme=None,
        )
        work = replace(stage, brief=view, excluded_documents=frozenset())
        summary = await extract(work)
        # Child claims verified on passages already processed for this criterion.
        again = await reoffer(work)
        worked = worked or bool(
            summary.passages or summary.reused or summary.skipped or again.reused
        )
    if worked:
        await verify(replace(stage, isolated=True))
    return worked


# --------------------------------------------------------------------------- reporting


async def report_context(
    stage: Stage,
) -> tuple[tuple[tuple[str, str, str], ...], tuple[str, ...], bool]:
    """Criteria researched by an open child (text, child question, child state), one
    dossier line per child, and whether a child is still running or eligible."""
    _, kids = await load(stage)
    texts = {criterion_key(c): c.text for c in stage.brief.criteria}
    delegated = tuple(
        (texts[k], c.question, f"{c.status}, coverage {c.record.get('coverage', 'not_assessed')}")
        for c in kids
        if c.open
        for k in c.record.get("takes_over") or ()
        if k in texts
    )
    done = {d["task"]: d for d in (await _run_settings(stage)).get("children_done") or []}
    lines = tuple(
        f"{c.question}: {c.status}; coverage {c.record.get('coverage', 'not_assessed')}"
        + (
            f"; ran in this execution as {done[str(c.task_id)]['run_id']}"
            f" ({done[str(c.task_id)]['stop']})"
            if str(c.task_id) in done
            else ""
        )
        + (
            "; authorised, not started (allocation too small)"
            if c.authorisation is not None and str(c.task_id) not in done and c.open
            else ""
        )
        for c in kids
    )
    return delegated, lines, await active(stage)


# --------------------------------------------------------------------------- proposals (P3)

WORD = re.compile(r"[a-z0-9]+")
SIMILAR = 0.6
REJECTIONS_SHOWN = 10


def _words(text: str) -> set[str]:
    return {w for w in WORD.findall(text.lower()) if len(w) > 2}


def overlap(a: str, b: str) -> float:
    left, right = _words(a), _words(b)
    union = left | right
    return len(left & right) / len(union) if union else 1.0


def _texts(child: Child) -> list[str]:
    return [v["text"] for v in (child.record.get("criteria") or {}).values()]


def check(
    brief: Brief,
    proposal: ProposedInvestigation,
    states: Mapping[str, CriterionState],
    kids: list[Child],
    programme: uuid.UUID,
) -> tuple[str | None, str]:
    """§7: the reason a proposal is refused (None when accepted) and its identity.
    Deterministic; shared vocabulary alone never refuses a proposal."""
    by_id = {c.criterion_id: criterion_key(c) for c in brief.criteria}
    named = {i for c in proposal.criteria for i in c.contributes_to} | set(proposal.takes_over)
    criteria = tuple(
        Criterion(c.id, c.text, tuple(by_id[i] for i in c.contributes_to if i in by_id))
        for c in proposal.criteria
    )
    key = investigation_key(
        role="child",
        parent=programme,
        question=proposal.question,
        criterion_keys=(criterion_key(c) for c in criteria),
        jurisdiction=brief.jurisdiction,
        languages=brief.required_languages,
    )
    if len({c.id for c in proposal.criteria}) != len(proposal.criteria):
        return "its criterion ids repeat", key
    if named - set(by_id):
        return f"unknown programme criteria {sorted(named - set(by_id))}", key
    for criterion_id in sorted(named):
        state = states.get(criterion_id)
        if state is None or state.status is CriterionStatus.ANSWERED:
            return f"criterion {criterion_id} has no open gap", key
        if state.search_value == "none" or not state.gaps:
            return f"criterion {criterion_id} has no recorded gap worth researching", key
    taken = {by_id[i] for i in proposal.takes_over}
    if taken & taken_over(kids):
        return "a criterion it would take over is held by another open child", key
    contributes = {k for c in criteria for k in c.parents}
    for kid in kids:
        if kid.record.get("key") == key or str(kid.task_id) == key:
            return f"it duplicates investigation {kid.task_id}", key
        if (
            set(kid.record.get("takes_over") or ()) == taken
            and set(kid.record.get("contributes_to") or ()) == contributes
            and overlap(kid.question, proposal.question) >= SIMILAR
            and all(
                any(overlap(c.text, existing) >= SIMILAR for existing in _texts(kid))
                for c in criteria
            )
        ):
            return f"it is equivalent to investigation {kid.task_id}", key
    return None, key


async def consider(
    stage: Stage,
    proposals: list[ProposedInvestigation],
    states: Mapping[str, CriterionState],
    round_no: int,
) -> list[str | None]:
    """Accept or refuse each proposal; accepted ones become child tasks awaiting a
    person. Returns the new task id for each proposal (None when refused)."""
    settings = stage.brief.programme
    created: list[str | None] = [None] * len(proposals)
    if not proposals or settings is None or settings.decomposition != "propose":
        return created
    accepted = 0
    async with stage.corpus.db.transaction() as session:
        task = await find(session, stage.brief.project_id, programme_key(stage.brief))
        parent = await session.get(ResearchRun, stage.run.run_id, with_for_update=True)
        if task is None or parent is None:
            return created
        rows = await children(session, task)
        kids = [Child(r.id, r.status, {**r.provenance, "key": r.canonical_key}) for r in rows]
        made = len(parent.settings.get("proposals_accepted") or [])
        rejected = list(task.provenance.get("rejected_proposals") or [])
        new: list[dict[str, Any]] = []
        for index, proposal in enumerate(proposals):
            reason, key = check(stage.brief, proposal, states, kids, task.id)
            if reason is None and made + accepted >= settings.max_proposals:
                reason = "the proposal limit for this execution is reached"
            if reason is not None:
                rejected.append(
                    {
                        "question": proposal.question,
                        "reason": reason,
                        "run_id": str(stage.run.run_id),
                        "round": round_no,
                    }
                )
                continue
            by_id = {c.criterion_id: criterion_key(c) for c in stage.brief.criteria}
            criteria = tuple(
                Criterion(c.id, c.text, tuple(by_id[i] for i in c.contributes_to))
                for c in proposal.criteria
            )
            child = create_proposal(
                stage.brief,
                task,
                key=key,
                question=proposal.question,
                criteria=criteria,
                takes_over=[by_id[i] for i in proposal.takes_over],
                proposal={
                    "reason": proposal.reason,
                    "requested_usd": str(proposal.requested_usd),
                    "run_id": str(stage.run.run_id),
                    "round": round_no,
                    "at": _now(),
                },
            )
            session.add(child)
            await session.flush()
            kids.append(Child(child.id, child.status, {**child.provenance, "key": key}))
            new.append({"task": str(child.id), "question": proposal.question})
            created[index] = str(child.id)
            accepted += 1
        task.provenance = {**task.provenance, "rejected_proposals": rejected[-REJECTIONS_SHOWN:]}
        parent.settings = {
            **parent.settings,
            "proposals_accepted": [*(parent.settings.get("proposals_accepted") or []), *new],
        }
    return created


async def suggest_continuations(
    stage: Stage, suggestions: list[tuple[str, str, list[str]]], round_no: int
) -> None:
    """Note on each child that the planner suggests running it again; this
    authorises nothing (a person decides)."""
    async with stage.corpus.db.transaction() as session:
        for task_id, reason, _ in suggestions:
            task = await session.get(ResearchTask, uuid.UUID(task_id), with_for_update=True)
            if task is None:
                continue
            noted = [
                *(task.provenance.get("continuation_suggested") or []),
                {
                    "run_id": str(stage.run.run_id),
                    "round": round_no,
                    "reason": reason,
                    "at": _now(),
                },
            ]
            task.provenance = {**task.provenance, "continuation_suggested": noted[-5:]}


async def gap_children(stage: Stage, plan: Plan) -> dict[str, tuple[str, ...]]:
    """Per gap, the states (``child_state``) of the children serving it: those the
    planner proposed or suggested continuing for it, and open children taking over
    its criterion. A suggested continuation of a child that is not researching waits
    for a person."""
    _, kids = await load(stage)
    done = {d["task"] for d in (await _run_settings(stage)).get("children_done") or []}
    states = {str(c.task_id): child_state(c, done) for c in kids}
    result: dict[str, list[str]] = {}
    for task, link in plan.children.items():
        state = states.get(task)
        if state is None:
            continue
        if link.get("kind") == "continuation" and state not in {"running", "authorised"}:
            state = "awaiting_authorisation"
        for gap in link.get("gaps") or ():
            result.setdefault(gap, []).append(state)
    for child in kids:
        if not child.open:
            continue
        for gap in plan.gaps.values():
            if gap.key in (child.record.get("takes_over") or ()):
                result.setdefault(gap.id, []).append(states[str(child.task_id)])
    return {g: tuple(v) for g, v in result.items()}


async def proposal_lines(stage: Stage) -> tuple[str, ...]:
    """Dossier lines: proposals this execution refused, and those accepted that
    await a person."""
    settings = await _run_settings(stage)
    run = str(stage.run.run_id)
    lines = [
        f"Round {r.get('round')}: refused \u201c{r['question']}\u201d: {r['reason']}"
        for r in await rejected(stage)
        if r.get("run_id") == run
    ]
    lines += [
        f"Accepted, awaiting a person: \u201c{a['question']}\u201d ({a['task']})"
        for a in settings.get("proposals_accepted") or []
    ]
    return tuple(lines)


async def rejected(stage: Stage) -> tuple[dict[str, Any], ...]:
    async with stage.corpus.db.transaction() as session:
        task = await find(session, stage.brief.project_id, programme_key(stage.brief))
        return tuple(task.provenance.get("rejected_proposals") or ()) if task else ()


# --------------------------------------------------------------------------- programme summary


async def write_summary(db: Database, brief: Brief, artifact_dir: Path | None) -> Path | None:
    """The living programme summary, regenerated after every programme and child
    execution: each investigation's lifecycle, coverage, authorisations, spend,
    executive summary, files and open work. Deterministic."""
    if artifact_dir is None or brief.programme is None:
        return None
    async with db.transaction() as session:
        task = await find(session, brief.project_id, programme_key(brief))
        if task is None:
            return None
        rows = [task, *await children(session, task)]
        runs: dict[str, ResearchRun] = {}
        spend: dict[str, Decimal] = {}
        ids = [
            e["run_id"] for t in rows for e in t.provenance.get("executions", []) if e.get("run_id")
        ]
        for found in await session.scalars(
            select(ResearchRun).where(ResearchRun.id.in_([uuid.UUID(i) for i in ids]))
        ):
            runs[str(found.id)] = found
        for run_id, total in await session.execute(
            select(UsageRecord.run_id, func.coalesce(func.sum(UsageRecord.cost), 0))
            .where(UsageRecord.run_id.in_([uuid.UUID(i) for i in ids]))
            .group_by(UsageRecord.run_id)
        ):
            spend[str(run_id)] = Decimal(total)
    folder = artifact_dir / "pipeline"
    out = [f"# Programme: {task.text}", "", f"Updated {_now()}", ""]
    for i, row in enumerate(rows):
        record = row.provenance
        role = "Programme" if i == 0 else "Child"
        out += [f"## {role}: {row.text}", ""]
        status = row.status + (
            f" ({record.get('blocked_reason')})" if row.status == "blocked" else ""
        )
        out.append(
            f"- Investigation {row.id}: {status}; coverage {record.get('coverage', 'not_assessed')}"
        )
        if record.get("ready_to_close"):
            out.append("- Ready for a person to close")
        if i:
            open_usd = [a["usd"] for a in record.get("authorisations", []) if not a.get("run_id")]
            out.append(
                "- Authorised, not yet run: " + (", ".join(f"${u}" for u in open_usd) or "none")
            )
            if record.get("proposal"):
                p = record["proposal"]
                out.append(f"- Proposed (${p['requested_usd']} requested): {p['reason']}")
            for c in record.get("continuation_suggested") or []:
                out.append(
                    f"- Continuation suggested by execution {c['run_id']} (a person decides):"
                    f" {c['reason']}"
                )
        own = [e for e in record.get("executions", []) if e.get("run_id")]
        latest_summary = ""
        latest_plan: dict[str, Any] = {}
        for execution in own:
            run_id = execution["run_id"]
            row_run = runs.get(run_id)
            names = [f"{run_id}{suffix}" for suffix in (".md", ".summary.md", ".dossier.md")]
            files = ", ".join(n for n in names if (folder / n).exists()) or "none"
            out.append(
                f"- Execution {run_id}"
                + (" (adopted)" if execution.get("adopted") else "")
                + f": {execution.get('stop', row_run.status if row_run else 'unknown')}"
                + f"; spend ${spend.get(run_id, Decimal(0))}; files {files}"
            )
            if row_run is not None:
                outcome = (row_run.settings or {}).get("outcome") or {}
                latest_summary = outcome.get("summary_markdown") or latest_summary
                latest_plan = (row_run.settings or {}).get("plan") or latest_plan
        gaps = (latest_plan.get("gaps") or {}).values()
        if gaps:
            out += ["", "Open gaps in the latest research plan:", ""]
            out += [
                f"- {g['text']}"
                + (
                    f" ({g['disposition'].replace('_', ' ')}: {g['reason']})"
                    if g.get("disposition")
                    else ""
                )
                for g in gaps
            ]
        if latest_summary:
            body = latest_summary.split("## Executive summary", 1)[-1].split("## Sources")[0]
            out += ["", "Latest executive summary:", "", body.strip()]
        out.append("")
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"programme-{task.id}.md"
    path.write_text("\n".join(out))
    return path
