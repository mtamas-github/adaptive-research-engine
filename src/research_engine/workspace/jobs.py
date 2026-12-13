"""Durable job submission and the worker's side of the job lifecycle.

A job is a request for the worker: ``execute`` (a new run of a frozen, validated
brief), ``resume`` (an interrupted run, under its original id and brief), ``plan`` (a
bounded plan draft) or ``sequence`` (an approved plan's investigations, one at a
time, within an explicit aggregate authority).

Safety:
- Submission is idempotent: a repeated request with the same key returns the job it
  created. A project has at most one queued or running research job.
- The worker claims one job atomically (``FOR UPDATE SKIP LOCKED``) under a lease,
  and never holds a transaction while research runs. Run ownership, fencing and
  interrupted-dispatch accounting are the repository's (``pipeline.repository``).
- A job whose worker vanished becomes ``interrupted``; nothing is retried
  automatically. A person resumes it explicitly (a new ``resume`` job, same run id).
- Cancelling a queued job dispatches nothing; cancelling a running one cancels its run
  through the same path as ``run cancel``.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from research_engine.config import Configuration
from research_engine.db.models import (
    AuditEvent,
    ExecutionJob,
    ResearchPlan,
    ResearchProject,
    ResearchRun,
)
from research_engine.db.session import Database
from research_engine.pipeline.brief_file import brief_from_data
from research_engine.pipeline.errors import ConfigError, RunRefused
from research_engine.pipeline.investigations import cancel as cancel_execution
from research_engine.pipeline.repository import UNFINISHED
from research_engine.workspace.plans import (
    PlanContent,
    brief_data,
    item_states,
    workspace_of,
)

JOB_LEASE = timedelta(seconds=120)
RESEARCH = ("execute", "resume", "plan")
ACTIVE = ("queued", "running")


def _now() -> datetime:
    return datetime.now(UTC)


def _usd(value: Any, what: str) -> Decimal:
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ConfigError(f"{what} must be an amount in USD") from None
    if amount <= 0:
        raise ConfigError(f"{what} must be positive")
    return amount


def check_authority(
    data: dict[str, Any], config: Configuration, anchor: Path, authority: dict[str, Any]
) -> dict[str, Any]:
    """The brief must load, paid execution must be explicitly allowed, and every
    approval-required model profile the brief uses must be named. Returns the
    authority to store with the job."""
    loaded = brief_from_data(data, anchor, config)
    if not authority.get("allow_paid"):
        raise ConfigError(
            "This execution calls paid providers; explicit paid authority is required"
        )
    needs = {n for n in loaded.profile_names.values() if config.models[n].requires_approval}
    approved = set(authority.get("approved_models") or [])
    if needs - approved:
        raise ConfigError(f"Approve these model profiles first: {sorted(needs - approved)}")
    return {
        "allow_paid": True,
        "approved_models": sorted(approved),
        "max_usd": str(loaded.brief.limits.max_usd),
        "fingerprint": loaded.brief.fingerprint(),
    }


async def _existing(session: AsyncSession, key: str) -> ExecutionJob | None:
    job: ExecutionJob | None = await session.scalar(
        select(ExecutionJob).where(ExecutionJob.idempotency_key == key)
    )
    return job


async def _check_project_free(session: AsyncSession, project_id: uuid.UUID) -> None:
    """One queued or running research job per project, and no unfinished run that the
    job would collide with (it must be resumed or cancelled first)."""
    busy = await session.scalar(
        select(ExecutionJob).where(
            ExecutionJob.project_id == project_id,
            ExecutionJob.kind.in_(RESEARCH),
            ExecutionJob.status.in_(ACTIVE),
        )
    )
    if busy is not None:
        raise RunRefused(f"Project {project_id} already has a {busy.status} job ({busy.id})")
    run = await session.scalar(
        select(ResearchRun).where(
            ResearchRun.project_id == project_id,
            or_(ResearchRun.status.in_(UNFINISHED), ResearchRun.status == "waiting"),
        )
    )
    if run is not None:
        raise RunRefused(
            f"Project {project_id} has an unfinished execution: run {run.id} ({run.status}). "
            "Resume or cancel it first"
        )


async def _add(session: AsyncSession, job: ExecutionJob) -> ExecutionJob:
    """Insert, or return the job an earlier identical request created."""
    try:
        async with session.begin_nested():
            session.add(job)
            await session.flush()
    except IntegrityError:
        found = await _existing(session, job.idempotency_key)
        if found is None:
            raise
        return found
    return job


async def submit_execution(
    session: AsyncSession,
    project_id: uuid.UUID,
    data: dict[str, Any],
    authority: dict[str, Any],
    config: Configuration,
    anchor: Path,
    idempotency_key: str,
    *,
    plan_id: uuid.UUID | None = None,
    item_key: str | None = None,
    sequence_id: uuid.UUID | None = None,
) -> ExecutionJob:
    """Queue a new run of a frozen brief. The run id is fixed now, so an interrupted
    execution is resumed under it."""
    found = await _existing(session, idempotency_key)
    if found is not None:
        return found
    if str(data.get("project_id")) != str(project_id):
        raise ConfigError("The brief belongs to another project")
    await session.get(ResearchProject, project_id, with_for_update=True)
    await _check_project_free(session, project_id)
    stored = check_authority(data, config, anchor, authority)
    job = ExecutionJob(
        project_id=project_id,
        kind="execute",
        status="queued",
        idempotency_key=idempotency_key,
        request={"brief": data},
        authority=stored,
        run_id=uuid.uuid4(),
        plan_id=plan_id,
        item_key=item_key,
        sequence_id=sequence_id,
    )
    return await _add(session, job)


async def submit_plan_item(
    session: AsyncSession,
    plan_id: uuid.UUID,
    item_key: str,
    authority: dict[str, Any],
    config: Configuration,
    anchor: Path,
    idempotency_key: str,
    sequence_id: uuid.UUID | None = None,
) -> ExecutionJob:
    """Run an approved plan's investigation, if it is eligible now."""
    found = await _existing(session, idempotency_key)
    if found is not None:
        return found
    plan = await session.get(ResearchPlan, plan_id)
    if plan is None:
        raise ConfigError(f"No plan {plan_id}")
    project = await session.get(ResearchProject, plan.project_id)
    assert project is not None
    workspace = workspace_of(project)
    states = {s["key"]: s for s in await item_states(session, plan, workspace)}
    if item_key not in states:
        raise ConfigError(f"No investigation {item_key!r} in revision {plan.revision}")
    if not states[item_key]["eligible"]:
        raise ConfigError(f"{item_key} cannot run now: " + "; ".join(states[item_key]["reasons"]))
    item = next(
        i for i in PlanContent.model_validate(plan.content).investigations if i.key == item_key
    )
    return await submit_execution(
        session,
        plan.project_id,
        brief_data(plan.project_id, workspace, item),
        authority,
        config,
        anchor,
        idempotency_key,
        plan_id=plan.id,
        item_key=item_key,
        sequence_id=sequence_id,
    )


async def submit_resume(
    session: AsyncSession,
    run_id: uuid.UUID,
    authority: dict[str, Any],
    config: Configuration,
    anchor: Path,
    idempotency_key: str,
) -> ExecutionJob:
    """Resume an interrupted run under its original id and frozen brief. Only runs
    the dashboard started keep their brief; a CLI run is resumed from the CLI."""
    found = await _existing(session, idempotency_key)
    if found is not None:
        return found
    run = await session.get(ResearchRun, run_id)
    if run is None:
        raise ConfigError(f"No run {run_id}")
    if not (run.status in UNFINISHED or run.status == "waiting"):
        raise ConfigError(f"Run {run_id} is {run.status}; only an unfinished run is resumed")
    origin = await session.scalar(
        select(ExecutionJob)
        .where(ExecutionJob.run_id == run_id, ExecutionJob.kind.in_(("execute", "resume")))
        .order_by(ExecutionJob.created_at)
        .limit(1)
    )
    if origin is None:
        raise ConfigError(
            f"Run {run_id} was not started from the dashboard; its brief is not stored here. "
            "Resume it with `research-engine pipeline run <brief> --run-id "
            f"{run_id} --allow-paid`"
        )
    await session.get(ResearchProject, run.project_id, with_for_update=True)
    busy = await session.scalar(
        select(ExecutionJob).where(
            ExecutionJob.project_id == run.project_id,
            ExecutionJob.kind.in_(RESEARCH),
            ExecutionJob.status.in_(ACTIVE),
        )
    )
    if busy is not None:
        raise RunRefused(f"Project {run.project_id} already has a {busy.status} job ({busy.id})")
    data = origin.request["brief"]
    stored = check_authority(data, config, anchor, authority)
    if stored["fingerprint"] != run.config_hash:
        raise ConfigError("The stored brief no longer matches the run's fingerprint")
    job = ExecutionJob(
        project_id=run.project_id,
        kind="resume",
        status="queued",
        idempotency_key=idempotency_key,
        request={"brief": data},
        authority=stored,
        run_id=run_id,
        plan_id=origin.plan_id,
        item_key=origin.item_key,
        sequence_id=origin.sequence_id,
    )
    return await _add(session, job)


async def submit_plan_draft(
    session: AsyncSession,
    plan_id: uuid.UUID,
    authority: dict[str, Any],
    config: Configuration,
    idempotency_key: str,
    *,
    selected: list[str],
    instructions: str,
    profile: str | None,
) -> ExecutionJob:
    found = await _existing(session, idempotency_key)
    if found is not None:
        return found
    plan = await session.get(ResearchPlan, plan_id)
    if plan is None or plan.status != "draft":
        raise ConfigError("Only a draft revision can be drafted into")
    if not authority.get("allow_paid"):
        raise ConfigError("Plan drafting calls a paid model; explicit paid authority is required")
    cap = _usd(authority.get("max_usd"), "The drafting cap")
    if cap > Decimal("5"):
        raise ConfigError("A plan draft is capped at $5")
    name = profile or config.agents.get("researcher", "")
    if name not in config.models:
        raise ConfigError(f"No model profile {name!r} for plan drafting")
    if config.models[name].requires_approval and name not in (
        authority.get("approved_models") or []
    ):
        raise ConfigError(f"Approve the model profile {name!r} first")
    content = PlanContent.model_validate(plan.content)
    unknown = set(selected) - {i.key for i in content.investigations}
    if unknown:
        raise ConfigError(f"Unknown investigations: {sorted(unknown)}")
    job = ExecutionJob(
        project_id=plan.project_id,
        kind="plan",
        status="queued",
        idempotency_key=idempotency_key,
        request={"selected": selected, "instructions": instructions, "profile": name},
        authority={
            "allow_paid": True,
            "max_usd": str(cap),
            "approved_models": sorted(authority.get("approved_models") or []),
        },
        plan_id=plan_id,
    )
    return await _add(session, job)


async def submit_sequence(
    session: AsyncSession,
    plan_id: uuid.UUID,
    authority: dict[str, Any],
    config: Configuration,
    idempotency_key: str,
) -> ExecutionJob:
    """Run an approved plan's eligible investigations one at a time. The aggregate
    cap bounds the sum of the caps of the executions it starts; it pauses on an unmet
    prerequisite, a failed or stopped execution, or an exhausted authority."""
    found = await _existing(session, idempotency_key)
    if found is not None:
        return found
    plan = await session.get(ResearchPlan, plan_id)
    if plan is None or plan.status != "approved":
        raise ConfigError("Only an approved revision can be executed")
    if not authority.get("allow_paid"):
        raise ConfigError(
            "Plan execution calls paid providers; explicit paid authority is required"
        )
    cap = _usd(authority.get("max_usd"), "The aggregate cap")
    active = await session.scalar(
        select(ExecutionJob).where(
            ExecutionJob.project_id == plan.project_id,
            ExecutionJob.kind == "sequence",
            ExecutionJob.status.in_(("queued", "running", "paused")),
        )
    )
    if active is not None:
        raise RunRefused(f"Plan execution {active.id} is already {active.status}")
    job = ExecutionJob(
        project_id=plan.project_id,
        kind="sequence",
        status="running",
        idempotency_key=idempotency_key,
        request={},
        authority={
            "allow_paid": True,
            "max_usd": str(cap),
            "approved_models": sorted(authority.get("approved_models") or []),
        },
        plan_id=plan_id,
        started_at=_now(),
        result={"committed_usd": "0", "started": []},
    )
    job = await _add(session, job)
    session.add(
        AuditEvent(
            project_id=plan.project_id,
            actor="human",
            event="plan_execution_authorised",
            details={"plan_id": str(plan_id), "job_id": str(job.id), "max_usd": str(cap)},
        )
    )
    return job


async def cancel(session: AsyncSession, job_id: uuid.UUID) -> ExecutionJob:
    """Cancel a job. Queued: nothing was dispatched. Running: its run is cancelled
    (unsettled calls charged at their bounds; the driver stops before its next call).
    A sequence stops admitting work and cancels its current execution."""
    job = await session.get(ExecutionJob, job_id, with_for_update=True)
    if job is None:
        raise ConfigError(f"No job {job_id}")
    if job.status not in ("queued", "running", "paused"):
        raise ConfigError(f"Job {job_id} is {job.status}")
    if job.kind == "sequence":
        current = await session.scalar(
            select(ExecutionJob).where(
                ExecutionJob.sequence_id == job.id, ExecutionJob.status.in_(ACTIVE)
            )
        )
        job.status, job.ended_at, job.error = "cancelled", _now(), "Cancelled by a person"
        if current is not None:
            await cancel(session, current.id)
        return job
    if job.status in ("queued", "paused"):
        job.status, job.ended_at, job.error = "cancelled", _now(), "Cancelled before it started"
        return job
    job.cancel_requested = True
    if job.run_id is not None:
        await cancel_run_now(session, job.project_id, job.run_id)
    return job


async def cancel_run_now(session: AsyncSession, project_id: uuid.UUID, run_id: uuid.UUID) -> bool:
    """The ``run cancel`` path: project lock, then the run (and a waiting programme's
    child). False when the run does not exist yet or has already ended."""
    await session.get(ResearchProject, project_id, with_for_update=True)
    run = await session.scalar(
        select(ResearchRun)
        .where(ResearchRun.id == run_id, ResearchRun.project_id == project_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if run is None or not (run.status in UNFINISHED or run.status == "waiting"):
        return False
    await cancel_execution(session, run)
    session.add(
        AuditEvent(project_id=project_id, run_id=run.id, actor="human", event="run_cancelled")
    )
    return True


# --------------------------------------------------------------------------- worker side


async def claim(db: Database, owner: str) -> ExecutionJob | None:
    """The oldest queued job, claimed atomically, when no other job runs (one active
    top-level execution at a time)."""
    async with db.transaction() as session:
        running = await session.scalar(
            select(func.count())
            .select_from(ExecutionJob)
            .where(ExecutionJob.kind.in_(RESEARCH), ExecutionJob.status == "running")
        )
        if running:
            return None
        job: ExecutionJob | None = await session.scalar(
            select(ExecutionJob)
            .where(ExecutionJob.kind.in_(RESEARCH), ExecutionJob.status == "queued")
            .order_by(
                (ExecutionJob.kind == "plan").desc(),  # short drafting first
                ExecutionJob.created_at,
            )
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if job is None:
            return None
        now = await session.scalar(select(func.now()))
        assert now is not None
        job.status, job.owner, job.expires_at, job.started_at = (
            "running",
            owner,
            now + JOB_LEASE,
            now,
        )
        job.version += 1
        return job


async def renew(db: Database, job_id: uuid.UUID, owner: str) -> bool:
    """Extend this worker's lease; False when the job is no longer its own."""
    async with db.transaction() as session:
        job = await session.get(ExecutionJob, job_id, with_for_update=True)
        if job is None or job.owner != owner or job.status != "running":
            return False
        now = await session.scalar(select(func.now()))
        assert now is not None
        job.expires_at = now + JOB_LEASE
        return True


async def cancel_requested(db: Database, job_id: uuid.UUID) -> bool:
    async with db.transaction() as session:
        return bool(
            await session.scalar(
                select(ExecutionJob.cancel_requested).where(ExecutionJob.id == job_id)
            )
        )


async def finish(
    db: Database,
    job_id: uuid.UUID,
    owner: str,
    status: str,
    result: dict[str, Any] | None = None,
    error: str | None = None,
) -> None:
    async with db.transaction() as session:
        job = await session.get(ExecutionJob, job_id, with_for_update=True)
        if job is None or job.owner != owner or job.status != "running":
            return
        job.status, job.ended_at, job.error = status, _now(), (error or None)
        job.result = {**(job.result or {}), **(result or {})}
        job.owner, job.expires_at = None, None
        job.version += 1


async def mark_interrupted(db: Database) -> list[uuid.UUID]:
    """Jobs whose worker's lease ran out: ``interrupted``, never retried
    automatically. Their runs' leases expire with them; a person resumes."""
    async with db.transaction() as session:
        stale = list(
            await session.scalars(
                select(ExecutionJob)
                .where(
                    ExecutionJob.kind.in_(RESEARCH),
                    ExecutionJob.status == "running",
                    ExecutionJob.expires_at < func.now(),
                )
                .with_for_update(skip_locked=True)
            )
        )
        for job in stale:
            job.status, job.ended_at = "interrupted", _now()
            job.error = "The worker stopped while the job ran; resume it explicitly"
            job.owner, job.expires_at = None, None
        return [j.id for j in stale]


async def continue_sequence(
    session: AsyncSession, job_id: uuid.UUID, authority: dict[str, Any]
) -> ExecutionJob:
    """A person continues a paused plan execution, with fresh explicit authority. A
    larger aggregate cap replaces the old one only through this call."""
    job = await session.get(ExecutionJob, job_id, with_for_update=True)
    if job is None or job.kind != "sequence":
        raise ConfigError(f"No plan execution {job_id}")
    if job.status != "paused":
        raise ConfigError(f"Plan execution {job_id} is {job.status}, not paused")
    if not authority.get("allow_paid"):
        raise ConfigError("Continuing calls paid providers; explicit paid authority is required")
    cap = _usd(authority.get("max_usd") or job.authority.get("max_usd"), "The aggregate cap")
    committed = Decimal((job.result or {}).get("committed_usd") or "0")
    if cap < committed:
        raise ConfigError(f"The cap cannot be below the ${committed} already committed")
    job.authority = {
        **job.authority,
        "max_usd": str(cap),
        "approved_models": sorted(
            authority.get("approved_models") or job.authority.get("approved_models") or []
        ),
    }
    job.status, job.error = "running", None
    job.version += 1
    session.add(
        AuditEvent(
            project_id=job.project_id,
            actor="human",
            event="plan_execution_continued",
            details={"job_id": str(job.id), "max_usd": str(cap)},
        )
    )
    return job
