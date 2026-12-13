"""Persistent investigations: research programmes and their bounded children.

An investigation is a ``ResearchTask`` row with ``provenance.kind = "investigation"``;
each execution of it is an ordinary pipeline run naming it in
``settings.investigation_task``. Four things are kept apart:

- execution status: the run's status and stop reason;
- research coverage: derived from stored assessments (``derive_coverage``);
- scheduling eligibility: derived (``eligible``), never stored;
- lifecycle: the task status. Automation only moves ``pending`` ↔ ``running`` (and
  creates proposals as ``blocked``); a person closes, defers, cancels, blocks or
  reopens.

A standalone brief (no ``programme`` section) is an investigation too
(``role="standalone"``), identified by its objective: question, criteria and scope,
never its limits, budgets, models or mode. Its executions continue its own research
plan; evidence, search history and criterion assessments stay shared by the project.
Starting a standalone brief is a person's request, so it reopens an investigation
set aside; one a person cancelled stays cancelled.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from research_engine.db.models import ResearchRun, ResearchTask
from research_engine.pipeline.brief import Adoption, Brief, ChildSpec, Criterion
from research_engine.pipeline.corpus import criterion_key, digest
from research_engine.pipeline.errors import ConfigError
from research_engine.pipeline.outcome import NOT_ASSESSED, CriterionState, CriterionStatus

# Task statuses an investigation may move between (shared with historical tasks).
TRANSITIONS = {
    "pending": {"running", "blocked", "cancelled", "deferred", "completed"},
    "running": {"completed", "failed", "blocked", "cancelled", "pending"},
    "failed": {"running", "cancelled", "deferred"},
    "blocked": {"pending", "cancelled", "deferred", "completed"},
    "completed": {"pending"},
    "deferred": {"pending", "cancelled"},
    "cancelled": set(),
}


def transition(task: ResearchTask, status: str) -> None:
    if status not in TRANSITIONS.get(task.status, set()):
        raise ValueError(f"Invalid task transition: {task.status} -> {status}")
    task.status = status
    task.version += 1


KIND = "investigation"
OPEN = frozenset({"pending", "running", "blocked", "failed"})
FINISHED_RUN = frozenset({"completed", "cancelled", "failed"})
CLOSABLE = frozenset({"sufficient", "exhausted"})
RUNNABLE = frozenset({"pending", "failed"})


def _normal(text: str) -> str:
    return " ".join(text.lower().split())


def investigation_key(
    *,
    role: str,
    parent: uuid.UUID | None,
    question: str,
    criterion_keys: Iterable[str],
    jurisdiction: str | None,
    languages: Iterable[str],
) -> str:
    """Identity of a research objective: role, parent, question, criteria and scope.
    Limits, mode and permissions are deliberately not part of it."""
    payload = {
        "kind": KIND,
        "role": role,
        "parent": str(parent) if parent else None,
        "question": _normal(question),
        "criteria": sorted(criterion_keys),
        "jurisdiction": _normal(jurisdiction) if jurisdiction else None,
        "languages": sorted(languages),
    }
    return digest(json.dumps(payload, sort_keys=True))


def programme_key(brief: Brief) -> str:
    return investigation_key(
        role="programme",
        parent=None,
        question=brief.question,
        criterion_keys=(criterion_key(c) for c in brief.criteria),
        jurisdiction=brief.jurisdiction,
        languages=brief.required_languages,
    )


def standalone_key(brief: Brief) -> str:
    """A research brief without a programme section. Its objective (question, criteria,
    scope) is its identity; limits, budgets, models and mode are not."""
    return investigation_key(
        role="standalone",
        parent=None,
        question=brief.question,
        criterion_keys=(criterion_key(c) for c in brief.criteria),
        jurisdiction=brief.jurisdiction,
        languages=brief.required_languages,
    )


def child_criteria(brief: Brief, spec: ChildSpec) -> tuple[Criterion, ...]:
    """The child's criteria, each naming the programme criterion keys it informs."""
    keys = {c.criterion_id: criterion_key(c) for c in brief.criteria}
    return tuple(
        Criterion(c.criterion_id, c.text, tuple(keys[p] for p in c.contributes_to))
        for c in spec.criteria
    )


def child_key(brief: Brief, programme: uuid.UUID, spec: ChildSpec) -> str:
    return investigation_key(
        role="child",
        parent=programme,
        question=spec.question,
        criterion_keys=(criterion_key(c) for c in child_criteria(brief, spec)),
        jurisdiction=brief.jurisdiction,
        languages=brief.required_languages,
    )


async def find(session: AsyncSession, project_id: uuid.UUID, key: str) -> ResearchTask | None:
    task: ResearchTask | None = await session.scalar(
        select(ResearchTask).where(
            ResearchTask.project_id == project_id, ResearchTask.canonical_key == key
        )
    )
    return task


async def children(session: AsyncSession, programme: ResearchTask) -> list[ResearchTask]:
    rows = await session.scalars(
        select(ResearchTask)
        .where(
            ResearchTask.project_id == programme.project_id,
            ResearchTask.parent_id == programme.id,
        )
        .order_by(ResearchTask.created_at, ResearchTask.id)
    )
    return [t for t in rows if t.provenance.get("kind") == KIND]


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _record(
    *,
    role: str,
    question: str,
    criteria: Iterable[Criterion],
    jurisdiction: str | None,
    languages: Iterable[str],
    **extra: Any,
) -> dict[str, Any]:
    return {
        "kind": KIND,
        "role": role,
        "question": question,
        "criteria": {
            c.criterion_id: {"key": criterion_key(c), "text": c.text, "parents": list(c.parents)}
            for c in criteria
        },
        "scope": {"jurisdiction": jurisdiction, "languages": sorted(languages)},
        "executions": [],
        "authorisations": [],
        **extra,
    }


def _task(
    project_id: uuid.UUID, key: str, question: str, provenance: dict[str, Any]
) -> ResearchTask:
    return ResearchTask(
        project_id=project_id,
        text=question,
        canonical_key=key,
        reason=KIND,
        completion_criteria="Closed by a person",
        provenance=provenance,
    )


async def open_programme(session: AsyncSession, brief: Brief, run: ResearchRun) -> ResearchTask:
    """At a new execution: find or create the programme, refuse unless it is open and
    runnable, record adoptions once, and mark it running."""
    key = programme_key(brief)
    task = await find(session, brief.project_id, key)
    if task is None:
        task = _task(
            brief.project_id,
            key,
            brief.question,
            _record(
                role="programme",
                question=brief.question,
                criteria=brief.criteria,
                jurisdiction=brief.jurisdiction,
                languages=brief.required_languages,
                adopted=[],
            ),
        )
        session.add(task)
        await session.flush()
    if task.status not in RUNNABLE:
        raise ConfigError(
            f"Investigation {task.id} is {task.status}"
            + (f" ({task.provenance.get('blocked_reason')})" if task.status == "blocked" else "")
            + "; a person must approve, reopen or resolve it before another execution"
        )
    assert brief.programme is not None
    await _adopt(session, brief, task, brief.programme.adopt)
    await ensure_children(session, brief, task)
    transition(task, "running")
    task.attempt_count += 1
    task.provenance = {
        **task.provenance,
        "executions": [
            *task.provenance.get("executions", []),
            {"run_id": str(run.id), "started_at": _now()},
        ],
    }
    run.settings = {**run.settings, "investigation_task": str(task.id)}
    return task


async def open_standalone(session: AsyncSession, brief: Brief, run: ResearchRun) -> ResearchTask:
    """At a new execution of a standalone brief: find or create its investigation and
    mark it running. The brief itself is a person's request to research, so an
    investigation set aside (blocked, deferred, completed) reopens; one a person
    cancelled does not."""
    key = standalone_key(brief)
    task = await find(session, brief.project_id, key)
    if task is None:
        task = _task(
            brief.project_id,
            key,
            brief.question,
            _record(
                role="standalone",
                question=brief.question,
                criteria=brief.criteria,
                jurisdiction=brief.jurisdiction,
                languages=brief.required_languages,
            ),
        )
        session.add(task)
        await session.flush()
    if task.status == "cancelled":
        raise ConfigError(f"Investigation {task.id} was cancelled by a person")
    if task.status != "running":  # running: an execution that ended without closing
        if task.status not in RUNNABLE:
            transition(task, "pending")
        transition(task, "running")
    task.attempt_count += 1
    task.provenance = {
        **task.provenance,
        "executions": [
            *task.provenance.get("executions", []),
            {"run_id": str(run.id), "started_at": _now()},
        ],
    }
    run.settings = {**run.settings, "investigation_task": str(task.id)}
    return task


async def ensure_children(session: AsyncSession, brief: Brief, programme: ResearchTask) -> None:
    """Create a task for each static child the first time; its ``max_usd`` becomes the
    authorisation for one execution. Existing children are left as they are."""
    assert brief.programme is not None
    for spec in brief.programme.children:
        key = child_key(brief, programme.id, spec)
        if await find(session, brief.project_id, key) is not None:
            continue
        criteria = child_criteria(brief, spec)
        authorisations = (
            [{"usd": str(spec.max_usd), "source": "brief", "at": _now(), "run_id": None}]
            if spec.max_usd is not None
            else []
        )
        child = _task(
            brief.project_id,
            key,
            spec.question,
            _record(
                role="child",
                question=spec.question,
                criteria=criteria,
                jurisdiction=brief.jurisdiction,
                languages=brief.required_languages,
                spec_key=spec.key,
                contributes_to=sorted({k for c in criteria for k in c.parents}),
                takes_over=[
                    criterion_key(c) for c in brief.criteria if c.criterion_id in spec.takes_over
                ],
                max_rounds=spec.max_rounds,
            )
            | {"authorisations": authorisations},
        )
        child.parent_id, child.depth = programme.id, 1
        session.add(child)
    await session.flush()


async def _adopt(
    session: AsyncSession, brief: Brief, programme: ResearchTask, adoptions: Iterable[Adoption]
) -> None:
    """Record finished historical runs as executions; never rewrite them."""
    done = {a["run_id"] for a in programme.provenance.get("adopted", [])}
    added = []
    for item in adoptions:
        if str(item.run_id) in done:
            continue
        old = await session.get(ResearchRun, item.run_id)
        if old is None or old.project_id != brief.project_id:
            raise ConfigError(f"Adopted run {item.run_id} is not in this project")
        if old.config_hash != item.fingerprint:
            raise ConfigError(f"Adopted run {item.run_id} ran with a different brief")
        if old.status not in FINISHED_RUN:
            raise ConfigError(f"Adopted run {item.run_id} has not finished")
        record = {"run_id": str(item.run_id), "adopted": True, "stop": old.stop_reason}
        if item.role == "child":
            await _adopt_child(session, brief, programme, item, record)
        added.append({"run_id": str(item.run_id), "as": item.role})
        if item.role == "programme":
            programme.provenance = {
                **programme.provenance,
                "executions": [*programme.provenance.get("executions", []), record],
            }
    if added:
        programme.provenance = {
            **programme.provenance,
            "adopted": [*programme.provenance.get("adopted", []), *added],
        }


async def _adopt_child(
    session: AsyncSession,
    brief: Brief,
    programme: ResearchTask,
    item: Adoption,
    record: dict[str, Any],
) -> None:
    key = investigation_key(
        role="child",
        parent=programme.id,
        question=item.question,
        criterion_keys=(criterion_key(c) for c in item.criteria),
        jurisdiction=item.jurisdiction,
        languages=item.languages,
    )
    child = await find(session, brief.project_id, key)
    if child is None:
        programme_keys = {criterion_key(c) for c in brief.criteria}
        child = _task(
            brief.project_id,
            key,
            item.question,
            _record(
                role="child",
                question=item.question,
                criteria=item.criteria,
                jurisdiction=item.jurisdiction,
                languages=item.languages,
                contributes_to=sorted(
                    {k for c in item.criteria for k in c.parents} & programme_keys
                ),
                takes_over=[],
            ),
        )
        child.parent_id, child.depth = programme.id, 1
        session.add(child)
        await session.flush()
    coverage = await _assessed_coverage(session, brief.project_id, item.criteria)
    child.provenance = {
        **child.provenance,
        "executions": [*child.provenance.get("executions", []), record],
        **({"coverage": coverage, "ready_to_close": coverage in CLOSABLE} if coverage else {}),
    }


async def _assessed_coverage(
    session: AsyncSession, project_id: uuid.UUID, criteria: Iterable[Criterion]
) -> str | None:
    """An adopted child's coverage, derived from its newest stored assessment covering
    all its criteria (as ``close_execution`` records it for executions run here)."""
    from research_engine.db.models import AuditEvent
    from research_engine.pipeline.knowledge import _state_from_json

    items = list(criteria)
    keys = {criterion_key(c): c.criterion_id for c in items}
    rows = await session.scalars(
        select(AuditEvent.details)
        .where(AuditEvent.project_id == project_id, AuditEvent.event == "round_assessed")
        .order_by(AuditEvent.created_at.desc())
    )
    for details in rows:
        saved = details.get("criteria") or {}
        if keys.keys() <= saved.keys():
            return derive_coverage(
                {cid: _state_from_json(cid, saved[k]) for k, cid in keys.items()}
            )
    return None


def derive_coverage(states: Mapping[str, CriterionState], children_active: bool = False) -> str:
    """sufficient | partial | exhausted | not_assessed, over every criterion of the full
    brief. Work still running or eligible in a child keeps a programme ``partial``."""
    values = list(states.values())
    if not values or any(s.answer == NOT_ASSESSED for s in values):
        return "not_assessed"
    if children_active:
        return "partial"
    if all(s.status is CriterionStatus.ANSWERED and not s.stale for s in values):
        return "sufficient"
    if all((s.status is CriterionStatus.ANSWERED and not s.stale) or s.exhausted for s in values):
        return "exhausted"
    return "partial"


async def close_execution(
    session: AsyncSession,
    run: ResearchRun,
    *,
    stop: str,
    coverage: str,
    blocked_reason: str | None = None,
) -> None:
    """At the end of an execution: back to ``pending`` (or ``blocked`` when a person
    must act), with the execution's coverage recorded. Never closes the investigation."""
    task_id = run.settings.get("investigation_task")
    if not task_id:
        return
    task = await session.get(ResearchTask, uuid.UUID(task_id), with_for_update=True)
    if task is None:
        return
    if task.status == "running":
        transition(task, "blocked" if blocked_reason else "pending")
    executions = [
        {**e, "stop": stop, "coverage": coverage, "ended_at": _now()}
        if e.get("run_id") == str(run.id) and not e.get("adopted")
        else e
        for e in task.provenance.get("executions", [])
    ]
    task.provenance = {
        **task.provenance,
        "executions": executions,
        "coverage": coverage,
        "ready_to_close": coverage in CLOSABLE,
        "blocked_reason": blocked_reason if task.status == "blocked" else None,
    }


async def release(session: AsyncSession, run: ResearchRun, stop: str) -> None:
    """An execution that ends without a report (superseded or cancelled): its
    investigation returns to ``pending`` so a person or a new execution can go on."""
    task_id = run.settings.get("investigation_task")
    if not task_id:
        return
    task = await session.get(ResearchTask, uuid.UUID(task_id), with_for_update=True)
    if task is None or task.status != "running":
        return
    transition(task, "pending")
    task.provenance = {
        **task.provenance,
        "executions": [
            {**e, "stop": stop, "ended_at": _now()} if e.get("run_id") == str(run.id) else e
            for e in task.provenance.get("executions", [])
        ],
    }


async def cancel(session: AsyncSession, run: ResearchRun) -> None:
    """Cancel an unfinished run. Its unsettled dispatches are charged at their bounds
    and its investigation is released. A waiting programme's open child run is
    cancelled the same way; a child never opened only has its task released. A driver
    still working stops at its next dispatch or save (``RunCancelled``)."""
    current = run.settings.get("current_child") or {}
    if current.get("run_id"):
        child = await session.get(ResearchRun, uuid.UUID(current["run_id"]), with_for_update=True)
        if child is not None and child.status not in FINISHED_RUN:
            await _cancel_run(session, child)
        else:
            task = await session.get(ResearchTask, uuid.UUID(current["task"]), with_for_update=True)
            if task is not None and task.status == "running":
                transition(task, "pending")
    await _cancel_run(session, run)


async def _cancel_run(session: AsyncSession, run: ResearchRun) -> None:
    from research_engine.pipeline.ledger import Totals
    from research_engine.pipeline.repository import RunState, charge_interrupted

    await charge_interrupted(
        session, RunState(run.id, run.project_id, run.wave, run.active_seconds or 0.0, Totals())
    )
    run.status, run.stop_reason = "cancelled", "human_cancelled"
    run.ended_at, run.active_started_at = datetime.now(UTC), None
    # A driver still working loses the run: its next dispatch or save stops.
    run.owner, run.owner_heartbeat_at, run.owner_expires_at = None, None, None
    await release(session, run, "cancelled")


# --------------------------------------------------------------------------- proposals


def create_proposal(
    brief: Brief,
    programme: ResearchTask,
    *,
    key: str,
    question: str,
    criteria: tuple[Criterion, ...],
    takes_over: list[str],
    proposal: dict[str, Any],
) -> ResearchTask:
    """A proposed child: ``blocked`` with ``blocked_reason=proposal``. It holds no
    ownership and no authorisation until a person approves it."""
    child = _task(
        brief.project_id,
        key,
        question,
        _record(
            role="child",
            question=question,
            criteria=criteria,
            jurisdiction=brief.jurisdiction,
            languages=brief.required_languages,
            contributes_to=sorted({k for c in criteria for k in c.parents}),
            takes_over=takes_over,
            max_rounds=None,
            proposal=proposal,
            blocked_reason="proposal",
        ),
    )
    child.parent_id, child.depth, child.status = programme.id, 1, "blocked"
    return child


# --------------------------------------------------------------------------- a person's actions


async def _get(session: AsyncSession, task_id: uuid.UUID) -> ResearchTask:
    task = await session.get(ResearchTask, task_id, with_for_update=True)
    if task is None or task.provenance.get("kind") != KIND:
        raise ConfigError(f"No investigation {task_id}")
    return task


def _authorise(task: ResearchTask, usd: str, source: str) -> None:
    if Decimal(usd) <= 0:
        raise ConfigError("An authorisation must be a positive amount")
    if task.provenance.get("role") != "child":
        raise ConfigError("Only child investigations take authorisations")
    task.provenance = {
        **task.provenance,
        "authorisations": [
            *task.provenance.get("authorisations", []),
            {"usd": usd, "source": source, "at": _now(), "run_id": None},
        ],
    }


async def _settle_programme(session: AsyncSession, child: ResearchTask) -> None:
    """When no proposal awaits a person any more, its programme is open again."""
    if child.parent_id is None:
        return
    programme = await _get(session, child.parent_id)
    if programme.status != "blocked" or programme.provenance.get("blocked_reason") != "proposal":
        return
    for other in await children(session, programme):
        if other.status == "blocked" and other.provenance.get("blocked_reason") == "proposal":
            return
    transition(programme, "pending")
    programme.provenance = {**programme.provenance, "blocked_reason": None}


async def approve(session: AsyncSession, task_id: uuid.UUID, usd: str) -> ResearchTask:
    task = await _get(session, task_id)
    if task.status != "blocked" or task.provenance.get("blocked_reason") != "proposal":
        raise ConfigError(f"Investigation {task_id} is not a proposal awaiting approval")
    transition(task, "pending")
    task.provenance = {**task.provenance, "blocked_reason": None, "approved_at": _now()}
    _authorise(task, usd, "approved")
    await _settle_programme(session, task)
    return task


async def reject(session: AsyncSession, task_id: uuid.UUID) -> ResearchTask:
    task = await _get(session, task_id)
    if task.status != "blocked" or task.provenance.get("blocked_reason") != "proposal":
        raise ConfigError(f"Investigation {task_id} is not a proposal awaiting approval")
    transition(task, "cancelled")
    await _settle_programme(session, task)
    return task


async def defer(session: AsyncSession, task_id: uuid.UUID) -> ResearchTask:
    task = await _get(session, task_id)
    transition(task, "deferred")
    await _settle_programme(session, task)
    return task


async def authorise(session: AsyncSession, task_id: uuid.UUID, usd: str) -> ResearchTask:
    """One more execution of a child; nothing reruns without one."""
    task = await _get(session, task_id)
    if task.status not in RUNNABLE:
        raise ConfigError(f"Investigation {task_id} is {task.status}; reopen or approve it first")
    _authorise(task, usd, "authorised")
    return task


async def close(session: AsyncSession, task_id: uuid.UUID) -> ResearchTask:
    task = await _get(session, task_id)
    if task.status == "running":
        raise ConfigError(f"Investigation {task_id} has an execution in progress")
    transition(task, "completed")
    task.provenance = {**task.provenance, "closed_at": _now()}
    return task


async def reopen(session: AsyncSession, task_id: uuid.UUID) -> ResearchTask:
    task = await _get(session, task_id)
    transition(task, "pending")
    task.provenance = {**task.provenance, "blocked_reason": None}
    return task


async def block(session: AsyncSession, task_id: uuid.UUID, reason: str) -> ResearchTask:
    if reason not in {"awaiting_input", "access_blocked"}:
        raise ConfigError("The reason must be awaiting_input or access_blocked")
    task = await _get(session, task_id)
    transition(task, "blocked")
    task.provenance = {**task.provenance, "blocked_reason": reason}
    return task
