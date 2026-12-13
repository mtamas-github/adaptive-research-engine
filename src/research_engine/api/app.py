"""The dashboard's HTTP API: thin typed routes over ``workspace`` services.

Reads never call a provider. Commands validate and persist; research and plan
drafting are queued for the worker, never run in a request. Errors a person can act
on are returned as ``{"detail": message}`` with 404 (not found) or 409 (refused).
"""

from __future__ import annotations

import uuid
import warnings
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from research_engine.api import schemas as s
from research_engine.config import Configuration, Settings, load_configuration
from research_engine.db.models import (
    AuditEvent,
    ExecutionJob,
    ResearchPlan,
    ResearchProject,
    ResearchRun,
    ResearchTask,
)
from research_engine.db.session import Database
from research_engine.pipeline import investigations as inv
from research_engine.pipeline.brief_file import DEFAULT_MODELS
from research_engine.pipeline.errors import ConfigError, EngineError
from research_engine.workspace import jobs, plans, reads


@dataclass
class Context:
    settings: Settings
    db: Database
    config: Configuration
    anchor: Path  # resolves relative brief paths
    token: str | None
    origins: frozenset[str]


def _context(request: Request) -> Context:
    ctx: Context = request.app.state.ctx
    return ctx


async def _session(request: Request) -> AsyncIterator[AsyncSession]:
    async with _context(request).db.transaction() as session:
        yield session


def _uuid(value: str, what: str = "id") -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError:
        raise HTTPException(404, f"Unknown {what}") from None


def _authority(a: s.Authority) -> dict[str, Any]:
    return {
        "allow_paid": a.allow_paid,
        "approved_models": a.approved_models,
        **({"max_usd": str(a.max_usd)} if a.max_usd is not None else {}),
    }


def _profiles(config: Configuration) -> list[s.ModelProfileOut]:
    roles: dict[str, list[str]] = {}
    for role, agent in DEFAULT_MODELS.items():
        roles.setdefault(config.agents.get(agent, ""), []).append(role)
    return [
        s.ModelProfileOut(
            name=name,
            provider=p.provider,
            model=p.model,
            requires_approval=p.requires_approval,
            max_context_chars=p.max_context_chars,
            max_output_tokens=p.max_output_tokens,
            roles=roles.get(name, []),
        )
        for name, p in sorted(config.models.items())
        if p.purpose == "chat"
    ]


async def _job_out(session: AsyncSession, job: ExecutionJob) -> dict[str, Any]:
    """A job just written: server-set columns are reloaded before serialising."""
    await session.flush()
    await session.refresh(job)
    return reads._job(job)


SessionDep = Depends(_session)
CtxDep = Depends(_context)
router = APIRouter(prefix="/api")


# --------------------------------------------------------------------------- system


@router.get("/system", response_model=s.System)
async def system(ctx: Context = CtxDep, session: AsyncSession = SessionDep) -> Any:
    revision = await session.scalar(text("SELECT version_num FROM research.alembic_version"))
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    try:
        with warnings.catch_warnings():  # alembic.ini predates path_separator
            warnings.simplefilter("ignore", DeprecationWarning)
            head = ScriptDirectory.from_config(Config("alembic.ini")).get_current_head()
    except Exception:  # the API may run without the migrations folder
        head = None
    running = list(
        await session.scalars(
            select(ExecutionJob).where(
                ExecutionJob.status == "running", ExecutionJob.kind != "sequence"
            )
        )
    )
    last = await session.scalar(select(func.max(ExecutionJob.started_at)))
    now = await session.scalar(select(func.now()))
    counts = {
        "projects": await session.scalar(select(func.count()).select_from(ResearchProject)) or 0,
        "runs": await session.scalar(select(func.count()).select_from(ResearchRun)) or 0,
        "queued_jobs": await session.scalar(
            select(func.count()).where(ExecutionJob.status == "queued")
        )
        or 0,
    }
    url = ctx.db.engine.url
    return {
        "database": f"{url.host}:{url.port}/{url.database}",
        "revision": revision,
        "expected_revision": head,
        "artifact_dir": str(ctx.settings.artifact_dir),
        "storage_dir": str(ctx.settings.storage_dir),
        "config_dir": str(ctx.settings.config_dir),
        "worker": {
            "running_jobs": [reads._job(j) for j in running],
            "lease_live": any(
                j.expires_at is not None and now is not None and j.expires_at > now for j in running
            ),
            "last_claim": reads._iso(last),
            "note": "Worker health is inferred from job leases; an idle worker leaves no trace",
        },
        "counts": counts,
        "models": _profiles(ctx.config),
        "auth_required": ctx.token is not None,
    }


@router.get("/models", response_model=list[s.ModelProfileOut])
async def models(ctx: Context = CtxDep) -> Any:
    return _profiles(ctx.config)


# --------------------------------------------------------------------------- projects


@router.get("/projects", response_model=list[s.ProjectSummary])
async def list_projects(session: AsyncSession = SessionDep) -> Any:
    return await reads.projects(session)


@router.post("/projects", response_model=s.ProjectSummary, status_code=201)
async def create_project(body: s.ProjectCreate, session: AsyncSession = SessionDep) -> Any:
    taken = await session.scalar(select(ResearchProject).where(ResearchProject.name == body.name))
    if taken is not None:
        raise ConfigError(f"A project named {body.name!r} exists")
    project = ResearchProject(
        name=body.name,
        description=body.workspace.objective[:8000],
        settings={"workspace": body.workspace.model_dump(mode="json")},
    )
    session.add(project)
    await session.flush()
    return next(p for p in await reads.projects(session) if p["id"] == str(project.id))


@router.get("/projects/{project_id}", response_model=s.Overview)
async def project_overview(
    project_id: str, ctx: Context = CtxDep, session: AsyncSession = SessionDep
) -> Any:
    return await reads.overview(
        session,
        _uuid(project_id),
        ctx.settings.artifact_dir,
        len(ctx.config.acquisition.permissions),
    )


@router.get("/projects/{project_id}/metrics", response_model=s.ProjectMetrics)
async def project_metrics(project_id: str, session: AsyncSession = SessionDep) -> Any:
    return await reads.project_metrics(session, _uuid(project_id))


@router.patch("/projects/{project_id}", response_model=s.ProjectSummary)
async def update_project(
    project_id: str, body: s.ProjectUpdate, session: AsyncSession = SessionDep
) -> Any:
    project = await session.get(ResearchProject, _uuid(project_id), with_for_update=True)
    if project is None:
        raise LookupError("No such project")
    if body.name is not None:
        project.name = body.name
    if body.status is not None:
        project.status = body.status
    if body.workspace is not None:
        # Future executions only: frozen briefs of runs and jobs are never touched.
        project.settings = {
            **(project.settings or {}),
            "workspace": body.workspace.model_dump(mode="json"),
        }
        if body.workspace.objective:
            project.description = body.workspace.objective[:8000]
    project.version += 1
    await session.flush()
    return next(p for p in await reads.projects(session) if p["id"] == str(project.id))


@router.get("/projects/{project_id}/configuration", response_model=s.Configuration)
async def configuration(
    project_id: str, ctx: Context = CtxDep, session: AsyncSession = SessionDep
) -> Any:
    project = await session.get(ResearchProject, _uuid(project_id))
    if project is None:
        raise LookupError("No such project")
    return {
        "project": {
            "id": str(project.id),
            "name": project.name,
            "description": project.description,
            "status": project.status,
            "created_at": reads._iso(project.created_at),
        },
        "workspace": plans.workspace_of(project),
        "other_settings": sorted(k for k in (project.settings or {}) if k != "workspace"),
        "models": _profiles(ctx.config),
        "default_models": {
            role: ctx.config.agents.get(agent, "") for role, agent in DEFAULT_MODELS.items()
        },
        "execution_profile": ctx.settings.execution_profile,
        "acquisition_permissions": len(ctx.config.acquisition.permissions),
        "permissions": reads.permissions_status(project, len(ctx.config.acquisition.permissions)),
    }


# --------------------------------------------------------------------------- investigations


@router.get("/projects/{project_id}/investigations", response_model=list[s.InvestigationSummary])
async def list_investigations(project_id: str, session: AsyncSession = SessionDep) -> Any:
    return await reads.investigations(session, _uuid(project_id))


async def _origin_brief(session: AsyncSession, task: ResearchTask) -> dict[str, Any] | None:
    """The latest dashboard-submitted brief of this investigation (same identity)."""
    for job in await session.scalars(
        select(ExecutionJob)
        .where(ExecutionJob.project_id == task.project_id, ExecutionJob.kind == "execute")
        .order_by(ExecutionJob.created_at.desc())
    ):
        data = (job.request or {}).get("brief")
        if data and plans.identity(data) == task.canonical_key:
            return dict(data)
    return None


@router.get("/investigations/{task_id}", response_model=s.InvestigationDetail)
async def investigation_detail(
    task_id: str, ctx: Context = CtxDep, session: AsyncSession = SessionDep
) -> Any:
    detail = await reads.investigation(session, _uuid(task_id), ctx.settings.artifact_dir)
    task = await session.get(ResearchTask, _uuid(task_id))
    assert task is not None
    detail["continuable"] = (
        task.provenance.get("role") == "standalone"
        and await _origin_brief(session, task) is not None
    )
    return detail


@router.put("/investigations/{task_id}/title", response_model=s.Message)
async def set_investigation_title(
    task_id: str, body: s.InvestigationTitle, session: AsyncSession = SessionDep
) -> Any:
    """A person's short title for an investigation (shown in place of its full question).
    Display only: it is not part of the investigation's identity or its briefs."""
    task = await session.get(ResearchTask, _uuid(task_id), with_for_update=True)
    if task is None or task.provenance.get("kind") != "investigation":
        raise LookupError("No such investigation")
    title = " ".join((body.title or "").split()) or None
    previous = task.provenance.get("title")
    provenance = {k: v for k, v in task.provenance.items() if k != "title"}
    task.provenance = {**provenance, "title": title} if title else provenance
    session.add(
        AuditEvent(
            project_id=task.project_id,
            task_id=task.id,
            actor="human",
            event="investigation_titled",
            details={"title": title, "previous": previous},
        )
    )
    return {"message": "Title saved" if title else "Title cleared"}


@router.post("/investigations/{task_id}/actions/{action}", response_model=s.Message)
async def investigation_action(
    task_id: str, action: str, body: s.InvestigationAction, session: AsyncSession = SessionDep
) -> Any:
    tid = _uuid(task_id)
    if action in {"approve", "authorise"}:
        if body.usd is None:
            raise ConfigError("An amount in USD is required")
        task = await getattr(inv, action)(session, tid, str(body.usd))
    elif action == "block":
        task = await inv.block(session, tid, body.reason or "")
    elif action in {"reject", "defer", "close", "reopen"}:
        task = await getattr(inv, action)(session, tid)
    else:
        raise LookupError(f"Unknown action {action}")
    session.add(
        AuditEvent(
            project_id=task.project_id,
            task_id=task.id,
            actor="human",
            event=f"investigation_{action}",
            details={k: str(v) for k, v in body.model_dump(exclude_none=True).items()},
        )
    )
    return {"message": f"Investigation {task.id}: {task.status}"}


@router.post("/investigations/{task_id}/continue", response_model=s.JobOut, status_code=202)
async def continue_investigation(
    task_id: str,
    body: s.ContinueInvestigation,
    ctx: Context = CtxDep,
    session: AsyncSession = SessionDep,
) -> Any:
    """A new bounded run of the same investigation (same objective, new limits)."""
    task = await session.get(ResearchTask, _uuid(task_id))
    if task is None or task.provenance.get("kind") != "investigation":
        raise LookupError("No such investigation")
    data = await _origin_brief(session, task)
    if data is None:
        raise ConfigError(
            "This investigation was not started from the dashboard; continue it with its brief "
            "through `research-engine pipeline run`"
        )
    if body.limits is not None:
        data["limits"] = {
            **data["limits"],
            "max_usd": str(body.limits.max_usd),
            "max_active_seconds": body.limits.max_active_seconds,
            "max_rounds": body.limits.max_rounds,
        }
    job = await jobs.submit_execution(
        session,
        task.project_id,
        data,
        _authority(body.authority),
        ctx.config,
        ctx.anchor,
        body.idempotency_key,
    )
    return await _job_out(session, job)


# --------------------------------------------------------------------------- knowledge


@router.get("/projects/{project_id}/findings", response_model=s.Findings)
async def list_findings(
    project_id: str,
    q: str | None = None,
    verification: str | None = None,
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    session: AsyncSession = SessionDep,
) -> Any:
    return await reads.findings(
        session, _uuid(project_id), q=q, verification=verification, offset=offset, limit=limit
    )


@router.get("/evidence/{evidence_id}", response_model=s.EvidenceDetail)
async def evidence_detail(evidence_id: str, session: AsyncSession = SessionDep) -> Any:
    return await reads.evidence(session, _uuid(evidence_id))


@router.get("/projects/{project_id}/sources", response_model=s.Sources)
async def list_sources(
    project_id: str,
    q: str | None = None,
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    session: AsyncSession = SessionDep,
) -> Any:
    return await reads.sources(session, _uuid(project_id), q, offset, limit)


@router.get("/projects/{project_id}/gaps", response_model=list[s.GapWithInvestigation])
async def list_gaps(
    project_id: str, include_closed: bool = False, session: AsyncSession = SessionDep
) -> Any:
    return await reads.knowledge_gaps(session, _uuid(project_id), include_closed=include_closed)


@router.get("/projects/{project_id}/conflicts", response_model=s.Conflicts)
async def list_conflicts(project_id: str, session: AsyncSession = SessionDep) -> Any:
    return await reads.conflicts(session, _uuid(project_id))


@router.get("/projects/{project_id}/consolidation", response_model=s.Consolidation)
async def consolidation(project_id: str, session: AsyncSession = SessionDep) -> Any:
    return await reads.consolidation(session, _uuid(project_id))


@router.post("/projects/{project_id}/assessments", response_model=s.Message, status_code=201)
async def record_assessment(
    project_id: str, body: s.AssessmentNote, session: AsyncSession = SessionDep
) -> Any:
    """A person's own assessment, rationale and assumptions (not generated)."""
    pid = _uuid(project_id)
    if await session.get(ResearchProject, pid) is None:
        raise LookupError("No such project")
    session.add(
        AuditEvent(
            project_id=pid,
            actor="human",
            event="assessment_recorded",
            details=body.model_dump(),
        )
    )
    return {"message": "Assessment recorded"}


# --------------------------------------------------------------------------- documents


@router.get("/projects/{project_id}/documents", response_model=list[s.DocumentOut])
async def list_documents(
    project_id: str, ctx: Context = CtxDep, session: AsyncSession = SessionDep
) -> Any:
    return await reads.documents(session, _uuid(project_id), ctx.settings.artifact_dir)


@router.get("/projects/{project_id}/documents/{doc_id}", response_model=s.DocumentText)
async def read_document(
    project_id: str,
    doc_id: str,
    download: bool = False,
    ctx: Context = CtxDep,
    session: AsyncSession = SessionDep,
) -> Any:
    doc = await reads.document(session, _uuid(project_id), doc_id, ctx.settings.artifact_dir)
    if download:
        name = (doc.get("run_id") or doc["type"]) + ".md"
        return PlainTextResponse(
            doc["markdown"],
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )
    return doc


# --------------------------------------------------------------------------- runs and jobs


@router.get("/runs", response_model=list[s.RunSummary])
async def list_runs(
    active: bool = False, limit: int = Query(100, ge=1, le=1000), session: AsyncSession = SessionDep
) -> Any:
    return await reads.runs(session, active_only=active, limit=limit)


@router.get("/projects/{project_id}/runs", response_model=list[s.RunSummary])
async def project_runs(project_id: str, session: AsyncSession = SessionDep) -> Any:
    return await reads.runs(session, _uuid(project_id), limit=500)


@router.get("/runs/{run_id}", response_model=s.RunDetail)
async def run_detail(run_id: str, ctx: Context = CtxDep, session: AsyncSession = SessionDep) -> Any:
    return await reads.run(session, _uuid(run_id), ctx.settings.artifact_dir)


@router.get("/dispatches/{dispatch_id}/response")
async def dispatch_response(dispatch_id: str, session: AsyncSession = SessionDep) -> Any:
    return await reads.dispatch_response(session, _uuid(dispatch_id))


@router.post("/runs/{run_id}/cancel", response_model=s.Message)
async def cancel_run(run_id: str, session: AsyncSession = SessionDep) -> Any:
    run = await session.get(ResearchRun, _uuid(run_id))
    if run is None:
        raise LookupError("No such run")
    if not await jobs.cancel_run_now(session, run.project_id, run.id):
        raise ConfigError(f"Run {run_id} is not active")
    for job in await session.scalars(
        select(ExecutionJob).where(ExecutionJob.run_id == run.id, ExecutionJob.status == "running")
    ):
        job.cancel_requested = True
    return {
        "message": "Run cancelled. Unsettled calls are charged at their bounds; a driver still "
        "running stops before its next call."
    }


@router.post("/runs/{run_id}/resume", response_model=s.JobOut, status_code=202)
async def resume_run(
    run_id: str, body: s.Submit, ctx: Context = CtxDep, session: AsyncSession = SessionDep
) -> Any:
    job = await jobs.submit_resume(
        session,
        _uuid(run_id),
        _authority(body.authority),
        ctx.config,
        ctx.anchor,
        body.idempotency_key,
    )
    return await _job_out(session, job)


@router.get("/jobs", response_model=list[s.JobOut])
async def list_jobs(project_id: str | None = None, session: AsyncSession = SessionDep) -> Any:
    return await reads.jobs(session, _uuid(project_id) if project_id else None)


@router.post("/jobs/{job_id}/cancel", response_model=s.JobOut)
async def cancel_job(job_id: str, session: AsyncSession = SessionDep) -> Any:
    return await _job_out(session, await jobs.cancel(session, _uuid(job_id)))


@router.post("/jobs/{job_id}/continue", response_model=s.JobOut)
async def continue_sequence(job_id: str, body: s.Submit, session: AsyncSession = SessionDep) -> Any:
    return await _job_out(
        session, await jobs.continue_sequence(session, _uuid(job_id), _authority(body.authority))
    )


# --------------------------------------------------------------------------- resources


@router.get("/projects/{project_id}/resources", response_model=s.Resources)
async def resources(project_id: str, session: AsyncSession = SessionDep) -> Any:
    return await reads.resources(session, _uuid(project_id))


# --------------------------------------------------------------------------- reviews


@router.get("/reviews", response_model=s.Reviews)
async def reviews(project_id: str | None = None, session: AsyncSession = SessionDep) -> Any:
    return await reads.reviews(session, _uuid(project_id) if project_id else None)


# --------------------------------------------------------------------------- plans


def _plan_summary(plan: ResearchPlan) -> dict[str, Any]:
    return {
        "id": str(plan.id),
        "project_id": str(plan.project_id),
        "revision": plan.revision,
        "status": plan.status,
        "based_on": str(plan.based_on) if plan.based_on else None,
        "created_at": reads._iso(plan.created_at),
        "updated_at": reads._iso(plan.updated_at),
        "approved_at": reads._iso(plan.approved_at),
        "approved_by": plan.approved_by,
        "investigations": len((plan.content or {}).get("investigations") or []),
        "version": plan.version,
    }


@router.get("/projects/{project_id}/plans", response_model=list[s.PlanSummary])
async def list_plans(project_id: str, session: AsyncSession = SessionDep) -> Any:
    rows = await session.scalars(
        select(ResearchPlan)
        .where(ResearchPlan.project_id == _uuid(project_id))
        .order_by(ResearchPlan.revision.desc())
    )
    return [_plan_summary(p) for p in rows]


@router.post("/projects/{project_id}/plans", response_model=s.PlanSummary, status_code=201)
async def create_plan(
    project_id: str, body: s.PlanCreate, session: AsyncSession = SessionDep
) -> Any:
    plan = await plans.create_revision(
        session,
        _uuid(project_id),
        body.content,
        _uuid(body.based_on, "revision") if body.based_on else None,
    )
    await session.flush()
    await session.refresh(plan)
    return _plan_summary(plan)


async def _plan_detail(ctx: Context, session: AsyncSession, plan: ResearchPlan) -> dict[str, Any]:
    await session.flush()
    await session.refresh(plan)  # server-set columns expire on flush
    project = await session.get(ResearchProject, plan.project_id)
    assert project is not None
    ws = plans.workspace_of(project)
    content = plans.PlanContent.model_validate(plan.content)
    plan_jobs = list(
        await session.scalars(
            select(ExecutionJob)
            .where(ExecutionJob.plan_id == plan.id)
            .order_by(ExecutionJob.created_at.desc())
        )
    )
    return {
        **_plan_summary(plan),
        "content": content,
        "issues": plans.validate(content, plan.project_id, ws, ctx.config, ctx.anchor),
        "states": await plans.item_states(session, plan, ws),
        "drafts": (plan.provenance or {}).get("drafts") or [],
        "jobs": [reads._job(j) for j in plan_jobs],
    }


async def _get_plan(session: AsyncSession, plan_id: str) -> ResearchPlan:
    plan = await session.get(ResearchPlan, _uuid(plan_id))
    if plan is None:
        raise LookupError("No such plan")
    return plan


@router.get("/plans/{plan_id}", response_model=s.PlanDetail)
async def plan_detail(
    plan_id: str, ctx: Context = CtxDep, session: AsyncSession = SessionDep
) -> Any:
    return await _plan_detail(ctx, session, await _get_plan(session, plan_id))


@router.put("/plans/{plan_id}", response_model=s.PlanDetail)
async def save_plan(
    plan_id: str, body: s.PlanSave, ctx: Context = CtxDep, session: AsyncSession = SessionDep
) -> Any:
    plan = await plans.update_draft(session, _uuid(plan_id), body.content, body.version)
    await session.flush()
    return await _plan_detail(ctx, session, plan)


@router.post("/plans/{plan_id}/approve", response_model=s.PlanDetail)
async def approve_plan(
    plan_id: str, ctx: Context = CtxDep, session: AsyncSession = SessionDep
) -> Any:
    plan = await plans.approve(session, _uuid(plan_id), ctx.config, ctx.anchor)
    await session.flush()
    return await _plan_detail(ctx, session, plan)


@router.post("/plans/{plan_id}/discard", response_model=s.PlanSummary)
async def discard_plan(plan_id: str, session: AsyncSession = SessionDep) -> Any:
    plan = await plans.discard(session, _uuid(plan_id))
    await session.flush()
    await session.refresh(plan)
    return _plan_summary(plan)


@router.post("/plans/{plan_id}/generate", response_model=s.JobOut, status_code=202)
async def generate_plan(
    plan_id: str, body: s.PlanGenerate, ctx: Context = CtxDep, session: AsyncSession = SessionDep
) -> Any:
    job = await jobs.submit_plan_draft(
        session,
        _uuid(plan_id),
        _authority(body.authority),
        ctx.config,
        body.idempotency_key,
        selected=body.selected,
        instructions=body.instructions,
        profile=body.profile,
    )
    return await _job_out(session, job)


@router.get("/plans/{plan_id}/briefs/{key}")
async def export_brief(plan_id: str, key: str, session: AsyncSession = SessionDep) -> Response:
    """The investigation's pipeline brief as YAML, for ``research-engine pipeline run``."""
    plan = await _get_plan(session, plan_id)
    project = await session.get(ResearchProject, plan.project_id)
    assert project is not None
    item = next(
        (i for i in plans.PlanContent.model_validate(plan.content).investigations if i.key == key),
        None,
    )
    if item is None:
        raise LookupError(f"No investigation {key}")
    data = plans.brief_data(plan.project_id, plans.workspace_of(project), item)
    header = (
        f"# Brief for plan revision {plan.revision} ({plan.status}), investigation {key}.\n"
        "# Run: research-engine pipeline run <this file> --allow-paid\n"
    )
    return PlainTextResponse(
        header + yaml.safe_dump(data, sort_keys=False, allow_unicode=True),
        media_type="text/yaml; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="brief-{key}.yaml"'},
    )


@router.post("/plans/{plan_id}/items/{key}/run", response_model=s.JobOut, status_code=202)
async def run_item(
    plan_id: str,
    key: str,
    body: s.Submit,
    ctx: Context = CtxDep,
    session: AsyncSession = SessionDep,
) -> Any:
    job = await jobs.submit_plan_item(
        session,
        _uuid(plan_id),
        key,
        _authority(body.authority),
        ctx.config,
        ctx.anchor,
        body.idempotency_key,
    )
    return await _job_out(session, job)


@router.post("/plans/{plan_id}/items/{key}/accept", response_model=s.Message)
async def accept_item(
    plan_id: str, key: str, body: s.AcceptPrerequisite, session: AsyncSession = SessionDep
) -> Any:
    await plans.accept_prerequisite(session, _uuid(plan_id), key, body.note)
    return {"message": f"{key} accepted as a prerequisite"}


@router.post("/plans/{plan_id}/execute", response_model=s.JobOut, status_code=202)
async def execute_plan(
    plan_id: str, body: s.Submit, ctx: Context = CtxDep, session: AsyncSession = SessionDep
) -> Any:
    job = await jobs.submit_sequence(
        session, _uuid(plan_id), _authority(body.authority), ctx.config, body.idempotency_key
    )
    return await _job_out(session, job)


# --------------------------------------------------------------------------- application


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse({"detail": message}, status_code=status)


def create_app(settings: Settings | None = None, *, frontend_dir: Path | None = None) -> FastAPI:
    import os

    settings = settings or Settings()
    token = os.getenv("ARE_API_TOKEN") or None
    origins = frozenset(
        o.strip()
        for o in os.getenv(
            "ARE_API_ORIGINS",
            "http://localhost:5173,http://127.0.0.1:5173,http://localhost:8000,http://127.0.0.1:8000",
        ).split(",")
        if o.strip()
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        config = load_configuration(settings.config_dir, settings.execution_profile)
        db = Database(settings.database_url)
        app.state.ctx = Context(
            settings, db, config, settings.config_dir / "brief.yaml", token, origins
        )
        try:
            yield
        finally:
            await db.close()

    app = FastAPI(
        title="Adaptive Research Engine",
        version="1",
        lifespan=lifespan,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
    )

    @app.middleware("http")
    async def guard(request: Request, call_next: Any) -> Response:
        """Local safeguards: an optional bearer token, and cross-site writes refused
        (a state-changing request must come from an allowed origin)."""
        if request.url.path.startswith("/api"):
            if token is not None and request.headers.get("authorization") != f"Bearer {token}":
                return _error(401, "Authentication required")
            if request.method not in {"GET", "HEAD", "OPTIONS"}:
                origin = request.headers.get("origin")
                same = f"{request.url.scheme}://{request.headers.get('host', '')}"
                if origin is not None and origin != same and origin not in origins:
                    return _error(403, "Cross-site request refused")
                if "application/json" not in request.headers.get("content-type", ""):
                    return _error(415, "JSON body required")
        response: Response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        return response

    @app.exception_handler(LookupError)
    async def not_found(_: Request, error: LookupError) -> JSONResponse:
        return _error(404, str(error).strip("'\""))

    @app.exception_handler(EngineError)
    async def refused(_: Request, error: EngineError) -> JSONResponse:
        return _error(409, str(error))

    @app.exception_handler(IntegrityError)
    async def conflict(_: Request, error: IntegrityError) -> JSONResponse:
        return _error(409, "The request conflicts with the current state; reload and retry")

    @app.exception_handler(ValidationError)
    async def invalid(_: Request, error: ValidationError) -> JSONResponse:
        return _error(422, "; ".join(e["msg"] for e in error.errors()[:5]))

    app.include_router(router)

    if frontend_dir is not None and (frontend_dir / "index.html").is_file():
        index = frontend_dir / "index.html"
        app.mount("/assets", StaticFiles(directory=frontend_dir / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str) -> FileResponse:
            if path.startswith("api/"):
                raise HTTPException(404)
            file = (frontend_dir / path).resolve()
            if path and frontend_dir.resolve() in file.parents and file.is_file():
                return FileResponse(file)
            return FileResponse(index)

    return app


def default_app() -> FastAPI:
    import os

    frontend = os.getenv("ARE_FRONTEND_DIR", "frontend/dist")
    return create_app(frontend_dir=Path(frontend))


_ = Decimal  # re-exported for typing of request bodies
