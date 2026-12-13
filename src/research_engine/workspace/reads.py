"""Scoped, read-only views of projects for the dashboard. No model or provider calls.

Every view reads authoritative records as stored: run status, stop reason, coverage,
lifecycle and report state stay separate dimensions; anything not recorded is
returned as ``None`` (shown as unavailable), never estimated.
"""

from __future__ import annotations

import re
import uuid
from collections import Counter, defaultdict
from collections.abc import Iterable
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import Select, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from research_engine.db.models import (
    AcquisitionDocument,
    AgentExecution,
    Assumption,
    AuditEvent,
    Claim,
    Contradiction,
    Evidence,
    ExecutionJob,
    HumanReview,
    ResearchPlan,
    ResearchProject,
    ResearchRun,
    ResearchTask,
    Source,
    SourcePassage,
    UsageRecord,
)
from research_engine.pipeline.repository import UNFINISHED
from research_engine.workspace.plans import workspace_of

LIVE = (*UNFINISHED, "waiting")


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def _usd(value: Any) -> str:
    return str(Decimal(value or 0).quantize(Decimal("0.000001")))


async def _project(session: AsyncSession, project_id: uuid.UUID) -> ResearchProject:
    project = await session.get(ResearchProject, project_id)
    if project is None:
        raise LookupError(f"No project {project_id}")
    return project


def run_kind(run: ResearchRun) -> str:
    settings = run.settings or {}
    if run.mode == "planning" or settings.get("kind") == "planning":
        return "planning"
    if settings.get("programme_run"):
        return "child"
    if "criteria" not in settings and "outcome" not in settings:
        return "historical"
    return "pipeline"


def _owner_live(run: ResearchRun, now: Any) -> bool:
    return bool(run.owner and run.owner_expires_at and run.owner_expires_at > now)


def run_state(run: ResearchRun, now: Any, job: ExecutionJob | None = None) -> str:
    """The execution dimension only: queued is a job state, waiting is a programme
    waiting for its child, interrupted is an unfinished run with no live driver."""
    if run.status in UNFINISHED:
        return "running" if _owner_live(run, now) else "interrupted"
    if run.status == "waiting":
        return "waiting_on_child" if _owner_live(run, now) else "interrupted"
    return run.status


async def _spend_by_run(
    session: AsyncSession, project_id: uuid.UUID | None = None
) -> dict[uuid.UUID, dict[str, Decimal]]:
    query = select(
        UsageRecord.run_id,
        UsageRecord.cost_kind,
        func.coalesce(func.sum(UsageRecord.cost), 0),
    ).group_by(UsageRecord.run_id, UsageRecord.cost_kind)
    if project_id is not None:
        query = query.where(UsageRecord.project_id == project_id)
    out: dict[uuid.UUID, dict[str, Decimal]] = defaultdict(dict)
    for run_id, kind, total in await session.execute(query):
        out[run_id][kind] = Decimal(total)
    return out


def _spend(parts: dict[str, Decimal] | None) -> dict[str, str]:
    parts = parts or {}
    return {
        "total": _usd(sum(parts.values(), Decimal(0))),
        "reported": _usd(parts.get("reported")),
        "estimated": _usd(sum((v for k, v in parts.items() if k != "reported"), Decimal(0))),
    }


# --------------------------------------------------------------------------- naming and linkage


def lead(text: str | None, limit: int = 90) -> str | None:
    """A text's opening sentence when it is short enough to serve as its title (criteria
    are written as "Short heading. Full description ...")."""
    parts = re.split(r"(?<=[.!?:])\s+", (text or "").strip(), maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        return None  # a single sentence is its own title
    first = parts[0].rstrip(".:").strip()
    return first if first and len(first) <= limit else None


async def _plan_titles(session: AsyncSession, project: ResearchProject) -> dict[str, str]:
    """Plan investigation titles by investigation identity: the approved revision first,
    then the newest other revisions."""
    from research_engine.workspace.plans import PlanContent, brief_data, identity

    ws = workspace_of(project)
    out: dict[str, str] = {}
    for plan in await session.scalars(
        select(ResearchPlan)
        .where(ResearchPlan.project_id == project.id, ResearchPlan.status != "discarded")
        .order_by((ResearchPlan.status == "approved").desc(), ResearchPlan.revision.desc())
    ):
        try:
            content = PlanContent.model_validate(plan.content)
        except ValueError:
            continue
        for item in content.investigations:
            out.setdefault(identity(brief_data(project.id, ws, item)), item.title)
    return out


def _title(task: ResearchTask, plan_titles: dict[str, str]) -> tuple[str | None, str | None]:
    """An investigation's short title and its origin: set by a person, taken from the plan
    investigation it runs, or the question's own short opening sentence."""
    own = (task.provenance or {}).get("title")
    if own:
        return str(own), "set"
    if task.canonical_key in plan_titles:
        return plan_titles[task.canonical_key], "plan"
    derived = lead(task.text)
    return (derived, "derived") if derived else (None, None)


async def _investigation_tasks(
    session: AsyncSession, project_ids: Iterable[uuid.UUID]
) -> list[ResearchTask]:
    return list(
        await session.scalars(
            select(ResearchTask)
            .where(
                ResearchTask.project_id.in_(list(project_ids)),
                ResearchTask.reason == "investigation",
            )
            .order_by(ResearchTask.depth, ResearchTask.created_at)
        )
    )


def _adoptions(tasks: Iterable[ResearchTask]) -> tuple[dict[str, str], set[str]]:
    """Runs recorded in investigations' ``executions`` (investigation id by run id), and
    those adopted: earlier runs a programme brief took over, which do not name the
    investigation in their own settings."""
    named: dict[str, str] = {}
    adopted: set[str] = set()
    for task in tasks:
        for entry in (task.provenance or {}).get("executions") or []:
            run_id = entry.get("run_id") if isinstance(entry, dict) else None
            if run_id:
                named.setdefault(str(run_id), str(task.id))
                if entry.get("adopted"):
                    adopted.add(str(run_id))
    return named, adopted


def _investigation_of(run: ResearchRun, named: dict[str, str]) -> str | None:
    linked = (run.settings or {}).get("investigation_task")
    return str(linked) if linked else named.get(str(run.id))


async def _task_runs(
    session: AsyncSession, project_id: uuid.UUID, tasks: Iterable[ResearchTask]
) -> dict[str, list[tuple[ResearchRun, bool]]]:
    """Each investigation's executions in start order, each flagged when adopted."""
    named, adopted = _adoptions(tasks)
    out: dict[str, list[tuple[ResearchRun, bool]]] = defaultdict(list)
    for run in await session.scalars(
        select(ResearchRun)
        .where(ResearchRun.project_id == project_id)
        .order_by(ResearchRun.started_at)
    ):
        task_id = _investigation_of(run, named)
        if task_id:
            out[task_id].append((run, str(run.id) in adopted))
    return out


def _count_rules(path: Path) -> tuple[int | None, str | None]:
    from research_engine.pipeline.brief_file import load_permissions

    try:
        return len(load_permissions(path)), None
    except Exception:  # noqa: BLE001 - reported, never raised: a status display only
        return None, "The file is missing, unreadable or not a valid permissions file"


def permissions_status(project: ResearchProject, installation_rules: int) -> dict[str, Any]:
    """Which acquisition permissions apply: the installation's configured rules, the
    project's own reviewed permissions file (used by dashboard submissions), and the file
    named by the command-line brief recorded on the project, when there is one."""
    sources = workspace_of(project).sources
    status: dict[str, Any] = {
        "use_acquisition_permissions": sources.use_acquisition_permissions,
        "installation_rules": installation_rules,
        "project_file": sources.permissions_file,
        "project_file_rules": None,
        "project_file_error": None,
        "recorded_brief": None,
        "recorded_brief_file": None,
        "recorded_brief_rules": None,
    }
    if sources.permissions_file:
        status["project_file_rules"], status["project_file_error"] = _count_rules(
            Path(sources.permissions_file)
        )
    brief = (project.settings or {}).get("brief_file")
    if isinstance(brief, str) and brief:
        status["recorded_brief"] = brief
        try:
            data = yaml.safe_load(Path(brief).read_text()) or {}
            named = (data.get("sources") or {}).get("permissions_file")
        except (OSError, yaml.YAMLError, AttributeError):
            named = None
        if isinstance(named, str) and named:
            status["recorded_brief_file"] = named
            status["recorded_brief_rules"], _ = _count_rules(Path(named))
    return status


def project_notices(
    project: ResearchProject,
    tasks: list[ResearchTask],
    adopted: int,
    approved_plan: bool,
    permissions: dict[str, Any],
) -> list[dict[str, str]]:
    """Explanations for what an older, command-line project shows differently. They
    describe; they never change recorded data."""
    ws = workspace_of(project)
    brief = permissions.get("recorded_brief")
    out: list[dict[str, str]] = []
    if not ws.objective.strip():
        out.append(
            {
                "code": "no_objective",
                "message": (
                    "This project was set up from the command line"
                    + (f" (brief {Path(brief).name})" if brief else "")
                    + ". Command-line briefs carry a question and criteria but no objective "
                    "or background, so these stay empty until someone fills them in under "
                    "Configuration. Each investigation keeps its own question and criteria."
                    if brief
                    else "No research objective has been written for this project yet. "
                    "Add one under Configuration."
                ),
            }
        )
    if tasks and not approved_plan:
        out.append(
            {
                "code": "no_plan",
                "message": (
                    "These investigations were run from the command line, outside a plan. A "
                    "plan is needed only to submit new investigations from the dashboard; "
                    "existing investigations keep their history either way."
                ),
            }
        )
    if adopted:
        out.append(
            {
                "code": "adopted_executions",
                "message": (
                    f"{adopted} earlier execution(s) were adopted into investigations by a "
                    "programme brief. They are counted under those investigations and marked "
                    "“adopted”."
                ),
            }
        )
    if (
        permissions["use_acquisition_permissions"]
        and not permissions["project_file"]
        and permissions["recorded_brief_file"]
    ):
        rules = permissions["recorded_brief_rules"]
        out.append(
            {
                "code": "permissions_not_set",
                "message": (
                    "The command-line briefs used the reviewed permissions file "
                    f"{permissions['recorded_brief_file']}"
                    + (f" ({rules} rules)" if rules is not None else "")
                    + ". Dashboard submissions use the project's own permissions file, which "
                    "is not set, so they would fall back to the installation's "
                    f"{permissions['installation_rules']} rule(s). Set it under Configuration "
                    "before running investigations from here."
                ),
            }
        )
    return out


def report_files(artifact_dir: Path | None, run_id: uuid.UUID | str) -> dict[str, str]:
    """The pipeline artifacts written for a run (``<artifact_dir>/pipeline``)."""
    if artifact_dir is None:
        return {}
    folder = artifact_dir / "pipeline"
    found = {}
    for kind, suffix in (("report", ".md"), ("summary", ".summary.md"), ("dossier", ".dossier.md")):
        if (folder / f"{run_id}{suffix}").is_file():
            found[kind] = f"{run_id}{suffix}"
    return found


# --------------------------------------------------------------------------- projects


async def projects(session: AsyncSession) -> list[dict[str, Any]]:
    rows = list(await session.scalars(select(ResearchProject).order_by(ResearchProject.created_at)))
    spend = dict(
        (pid, Decimal(total))
        for pid, total in await session.execute(
            select(UsageRecord.project_id, func.coalesce(func.sum(UsageRecord.cost), 0)).group_by(
                UsageRecord.project_id
            )
        )
    )
    tasks = defaultdict(list)
    for task in await session.scalars(
        select(ResearchTask).where(ResearchTask.reason == "investigation")
    ):
        tasks[task.project_id].append(task)
    activity = dict(
        (pid, last)
        for pid, last in await session.execute(
            select(
                ResearchRun.project_id,
                func.max(func.coalesce(ResearchRun.ended_at, ResearchRun.started_at)),
            ).group_by(ResearchRun.project_id)
        )
    )
    active = Counter(
        pid
        for (pid,) in await session.execute(
            select(ResearchRun.project_id).where(ResearchRun.status.in_(LIVE))
        )
    )
    queued = Counter(
        pid
        for (pid,) in await session.execute(
            select(ExecutionJob.project_id).where(ExecutionJob.status.in_(("queued", "running")))
        )
    )
    out = []
    for project in rows:
        ws = workspace_of(project)
        mine = tasks.get(project.id, [])
        out.append(
            {
                "id": str(project.id),
                "name": project.name,
                "objective": ws.objective or project.description,
                "status": project.status,
                "created_at": _iso(project.created_at),
                "last_activity": _iso(activity.get(project.id) or project.updated_at),
                "investigations": len(mine),
                "coverage": dict(
                    Counter(t.provenance.get("coverage", "not_assessed") for t in mine)
                ),
                "pending_reviews": sum(
                    1 for t in mine if t.status == "blocked" and t.provenance.get("blocked_reason")
                ),
                "active_runs": active.get(project.id, 0),
                "active_jobs": queued.get(project.id, 0),
                "recorded_usd": _usd(spend.get(project.id)),
            }
        )
    return out


async def investigations(session: AsyncSession, project_id: uuid.UUID) -> list[dict[str, Any]]:
    project = await _project(session, project_id)
    rows = await _investigation_tasks(session, [project_id])
    runs = await _task_runs(session, project_id, rows)
    titles = await _plan_titles(session, project)
    spend = await _spend_by_run(session, project_id)
    now = await session.scalar(select(func.now()))
    out = []
    for task in rows:
        record = task.provenance
        mine = runs.get(str(task.id), [])
        latest = mine[-1][0] if mine else None
        title, title_source = _title(task, titles)
        unspent = [a for a in record.get("authorisations", []) if not a.get("run_id")]
        out.append(
            {
                "id": str(task.id),
                "title": title,
                "title_source": title_source,
                "question": task.text,
                "role": record.get("role"),
                "parent_id": str(task.parent_id) if task.parent_id else None,
                "lifecycle": task.status,
                "blocked_reason": record.get("blocked_reason")
                if task.status == "blocked"
                else None,
                "coverage": record.get("coverage", "not_assessed"),
                "ready_to_close": bool(record.get("ready_to_close")),
                "criteria": len(record.get("criteria") or {}),
                "jurisdiction": (record.get("scope") or {}).get("jurisdiction"),
                "languages": (record.get("scope") or {}).get("languages") or [],
                "attempts": task.attempt_count,
                "executions": len(mine),
                "adopted_executions": sum(1 for _, adopted in mine if adopted),
                "spend_usd": _usd(
                    sum(
                        (sum(spend.get(r.id, {}).values(), Decimal(0)) for r, _ in mine), Decimal(0)
                    )
                ),
                "open_authorisations": [a.get("usd") for a in unspent],
                "latest_run": _run_brief(latest, now) if latest else None,
                "created_at": _iso(task.created_at),
            }
        )
    return out


def _run_brief(run: ResearchRun, now: Any) -> dict[str, Any]:
    outcome = (run.settings or {}).get("outcome") or {}
    return {
        "id": str(run.id),
        "status": run.status,
        "state": run_state(run, now),
        "stop_reason": run.stop_reason,
        "coverage": outcome.get("coverage"),
        "report": outcome.get("report"),
        "started_at": _iso(run.started_at),
        "ended_at": _iso(run.ended_at),
    }


async def _criterion_view(
    session: AsyncSession, project_id: uuid.UUID, record: dict[str, Any], runs: list[ResearchRun]
) -> list[dict[str, Any]]:
    """Each criterion with the latest assessment recorded for its key (any run of the
    project, newest first), marked with the run it came from."""
    criteria = record.get("criteria") or {}
    keys = {v["key"] for v in criteria.values()}
    latest: dict[str, tuple[dict[str, Any], str | None, Any]] = {}
    if keys:
        rows = await session.execute(
            select(AuditEvent.details, AuditEvent.run_id, AuditEvent.created_at)
            .where(AuditEvent.project_id == project_id, AuditEvent.event == "round_assessed")
            .order_by(AuditEvent.created_at.desc())
        )
        for details, run_id, at in rows:
            for key, state in (details.get("criteria") or {}).items():
                if key in keys and key not in latest:
                    latest[key] = (state, str(run_id) if run_id else None, at)
            if len(latest) == len(keys):
                break
    out = []
    for criterion_id, value in criteria.items():
        state, run_id, at = latest.get(value["key"], ({}, None, None))
        out.append(
            {
                "id": criterion_id,
                "key": value["key"],
                "title": lead(value.get("text", "")),
                "text": value.get("text", ""),
                "status": state.get("status", "not_assessed"),
                "answer": state.get("answer"),
                "gaps": state.get("gaps") or [],
                "stale": bool(state.get("stale")),
                "exhausted": bool(state.get("exhausted")),
                "search_value": state.get("search_value"),
                "evidence_ids": state.get("evidence_ids") or [],
                "assessed_in_run": run_id,
                "assessed_at": _iso(at),
            }
        )
    return out


def _gaps(run: ResearchRun | None) -> dict[str, Any]:
    plan = ((run.settings or {}).get("plan") or {}) if run is not None else {}
    gaps = plan.get("gaps") or {}
    queries = plan.get("queries") or []
    links = plan.get("links") or {}
    return {
        "run_id": str(run.id) if run is not None else None,
        "gaps": [
            {
                "id": gid,
                "criterion_id": g.get("criterion_id"),
                "text": g.get("text", ""),
                "attempts": g.get("attempts"),
                "evidence": g.get("evidence"),
                "worked": g.get("worked"),
                "disposition": g.get("disposition") or None,
                "reason": g.get("reason") or None,
                "status": g.get("status")
                or ("exhausted" if g.get("disposition") == "exhausted" else "open"),
                "queued_searches": [q["text"] for q in queries if gid in (q.get("gap_ids") or [])],
                "queued_links": [u for u, ids in links.items() if gid in ids],
            }
            for gid, g in gaps.items()
        ],
        "queued_searches": len(queries),
        "log": plan.get("log") or [],
    }


async def investigation(
    session: AsyncSession, task_id: uuid.UUID, artifact_dir: Path | None
) -> dict[str, Any]:
    task = await session.get(ResearchTask, task_id)
    if task is None or task.provenance.get("kind") != "investigation":
        raise LookupError(f"No investigation {task_id}")
    record = task.provenance
    project = await _project(session, task.project_id)
    linked = (await _task_runs(session, task.project_id, [task])).get(str(task.id), [])
    runs = [r for r, _ in linked]
    adopted = {r.id for r, a in linked if a}
    titles = await _plan_titles(session, project)
    title, title_source = _title(task, titles)
    now = await session.scalar(select(func.now()))
    spend = await _spend_by_run(session, task.project_id)
    children = list(
        await session.scalars(
            select(ResearchTask)
            .where(ResearchTask.parent_id == task.id)
            .order_by(ResearchTask.created_at)
        )
    )
    with_plan = next((r for r in reversed(runs) if (r.settings or {}).get("plan")), None)
    criteria = await _criterion_view(session, task.project_id, record, runs)
    evidence_ids = {e for c in criteria for e in c["evidence_ids"]}
    findings = await _findings(session, task.project_id, evidence_ids) if evidence_ids else []
    executions = []
    for run in reversed(runs):
        outcome = (run.settings or {}).get("outcome") or {}
        executions.append(
            {
                **_run_brief(run, now),
                "adopted": run.id in adopted,
                "mode": run.mode,
                "fingerprint": run.config_hash,
                "rounds": run.wave,
                "active_seconds": run.active_seconds,
                "spend": _spend(spend.get(run.id)),
                "review_reason": outcome.get("review_reason"),
                "files": report_files(artifact_dir, run.id),
                "programme_run": (run.settings or {}).get("programme_run"),
            }
        )
    programme_file = None
    if record.get("role") == "programme" and artifact_dir is not None:
        name = f"programme-{task.id}.md"
        if (artifact_dir / "pipeline" / name).is_file():
            programme_file = name
    return {
        "id": str(task.id),
        "project_id": str(task.project_id),
        "title": title,
        "title_source": title_source,
        "question": task.text,
        "role": record.get("role"),
        "lifecycle": task.status,
        "blocked_reason": record.get("blocked_reason") if task.status == "blocked" else None,
        "coverage": record.get("coverage", "not_assessed"),
        "ready_to_close": bool(record.get("ready_to_close")),
        "scope": record.get("scope") or {},
        "attempts": task.attempt_count,
        "authorisations": record.get("authorisations") or [],
        "proposal": record.get("proposal"),
        "parent_id": str(task.parent_id) if task.parent_id else None,
        "children": [
            {
                "id": str(c.id),
                "title": _title(c, titles)[0],
                "question": c.text,
                "lifecycle": c.status,
                "coverage": c.provenance.get("coverage", "not_assessed"),
                "blocked_reason": c.provenance.get("blocked_reason")
                if c.status == "blocked"
                else None,
            }
            for c in children
        ],
        "criteria": criteria,
        "gaps": _gaps(with_plan),
        "findings": findings,
        "executions": executions,
        "programme_summary": programme_file,
    }


# --------------------------------------------------------------------------- knowledge


async def _findings(
    session: AsyncSession, project_id: uuid.UUID, evidence_ids: set[str]
) -> list[dict[str, Any]]:
    ids = [uuid.UUID(e) for e in evidence_ids if _is_uuid(e)]
    rows = await session.execute(
        select(Evidence, Claim, Source)
        .join(Claim, Claim.id == Evidence.claim_id)
        .join(Source, Source.id == Evidence.source_id)
        .where(Evidence.project_id == project_id, Evidence.id.in_(ids))
    )
    return [_finding(e, c, s) for e, c, s in rows]


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


def _finding(e: Evidence, c: Claim, s: Source) -> dict[str, Any]:
    return {
        "evidence_id": str(e.id),
        "claim_id": str(c.id),
        "text": c.text,
        "kind": c.kind,
        "time_period": c.time_period,
        "units": c.units,
        "jurisdiction": c.jurisdiction,
        "verification": e.verification_status,
        "stance": e.stance,
        "excerpt": e.excerpt[:1200],
        "source": {
            "id": str(s.id),
            "title": s.title,
            "url": s.original_url,
            "publisher": s.publisher,
        },
    }


async def project_metrics(session: AsyncSession, project_id: uuid.UUID) -> dict[str, Any]:
    """Project-wide aggregates, independent of the paginated lists. Group records by
    creation day in UTC. Verification is the current verdict, not a historical snapshot.
    """
    await _project(session, project_id)
    dispatches: Counter[str] = Counter()
    completed_searches = 0
    for agent, status, count in await session.execute(
        select(AgentExecution.agent, AgentExecution.status, func.count())
        .where(AgentExecution.project_id == project_id)
        .group_by(AgentExecution.agent, AgentExecution.status)
    ):
        dispatches[agent] += count
        if agent == "search" and status == "completed":
            completed_searches = count

    days: dict[str, Counter[str]] = defaultdict(Counter)
    for key, model in (("documents", AcquisitionDocument), ("claims", Claim)):
        day = func.date(func.timezone("UTC", model.created_at))
        for date, count in await session.execute(
            select(day, func.count()).where(model.project_id == project_id).group_by(day)
        ):
            days[date.isoformat()][key] = count

    verification: Counter[str] = Counter()
    day = func.date(func.timezone("UTC", Evidence.created_at))
    for date, status, count in await session.execute(
        select(day, Evidence.verification_status, func.count())
        .where(Evidence.project_id == project_id)
        .group_by(day, Evidence.verification_status)
    ):
        verification[status] += count
        if status == "verified":
            days[date.isoformat()]["verified"] = count
    contradictions = {
        status: count
        for status, count in await session.execute(
            select(Contradiction.status, func.count())
            .where(Contradiction.project_id == project_id)
            .group_by(Contradiction.status)
        )
    }
    return {
        "dispatches": dict(dispatches),
        "completed_searches": completed_searches,
        "verification": dict(verification),
        "contradictions": contradictions,
        "activity": [
            {
                "date": date,
                "documents": counts["documents"],
                "claims": counts["claims"],
                "verified": counts["verified"],
            }
            for date, counts in sorted(days.items())
        ],
    }


async def findings(
    session: AsyncSession,
    project_id: uuid.UUID,
    *,
    q: str | None = None,
    verification: str | None = None,
    offset: int = 0,
    limit: int = 50,
) -> dict[str, Any]:
    """Claims with their evidence, verified first. A claim is only as strong as the
    verifier's verdict on its evidence; unverified and rejected stay distinguishable."""
    await _project(session, project_id)
    query: Select[Any] = (
        select(Evidence, Claim, Source)
        .join(Claim, Claim.id == Evidence.claim_id)
        .join(Source, Source.id == Evidence.source_id)
        .where(Evidence.project_id == project_id)
    )
    if verification:
        query = query.where(Evidence.verification_status == verification)
    if q:
        like = f"%{q.strip()}%"
        query = query.where(or_(Claim.text.ilike(like), Source.title.ilike(like)))
    total = await session.scalar(select(func.count()).select_from(query.subquery()))
    rows = await session.execute(
        query.order_by(
            (Evidence.verification_status == "verified").desc(), Evidence.created_at.desc()
        )
        .offset(offset)
        .limit(min(limit, 200))
    )
    counts = dict(
        (k, n)
        for k, n in await session.execute(
            select(Evidence.verification_status, func.count())
            .where(Evidence.project_id == project_id)
            .group_by(Evidence.verification_status)
        )
    )
    return {"total": total or 0, "counts": counts, "items": [_finding(*r) for r in rows]}


async def evidence(session: AsyncSession, evidence_id: uuid.UUID) -> dict[str, Any]:
    """The full trail: claim, verdict, permitted passage, retained version, source."""
    found = (
        await session.execute(
            select(Evidence, Claim, Source)
            .join(Claim, Claim.id == Evidence.claim_id)
            .join(Source, Source.id == Evidence.source_id)
            .where(Evidence.id == evidence_id)
        )
    ).one_or_none()
    if found is None:
        raise LookupError(f"No evidence {evidence_id}")
    e, c, s = found
    passage = await session.get(SourcePassage, e.passage_id) if e.passage_id else None
    document = (
        await session.get(AcquisitionDocument, passage.acquisition_document_id)
        if passage is not None
        else None
    )
    others = list(
        await session.scalars(
            select(Evidence).where(Evidence.claim_id == c.id, Evidence.id != e.id)
        )
    )
    return {
        **_finding(e, c, s),
        "excerpt": e.excerpt,
        "locator": e.locator,
        "extraction_method": e.extraction_method,
        "verdict": (e.provenance or {}).get("verdict"),
        "found_in_run": (e.provenance or {}).get("run_id"),
        "claim": {
            "id": str(c.id),
            "text": c.text,
            "status": c.status,
            "kind": c.kind,
            "criterion_keys": (c.provenance or {}).get("criterion_keys") or [],
            "reused_from": (c.provenance or {}).get("reused_from"),
            "confidence_rationale": c.confidence_rationale or None,
        },
        "passage": (
            {
                "id": str(passage.id),
                "locator": passage.locator,
                "text": passage.text,
                "start": passage.start_offset,
                "end": passage.end_offset,
            }
            if passage is not None
            else None
        ),
        "document": (
            {
                "id": str(document.id),
                "retrieved_at": _iso(document.retrieved_at),
                "text_hash": document.text_hash,
                "byte_size": document.byte_size,
                "policy_hash": document.policy_hash,
            }
            if document is not None
            else None
        ),
        "source_detail": {
            "original_url": s.original_url,
            "canonical_url": s.canonical_url,
            "published_at": s.published_at,
            "retrieved_at": _iso(s.retrieved_at),
            "license_constraints": s.license_constraints,
            "retrieval_status": s.retrieval_status,
        },
        "other_evidence": [
            {"id": str(o.id), "verification": o.verification_status, "stance": o.stance}
            for o in others
        ],
    }


async def sources(
    session: AsyncSession, project_id: uuid.UUID, q: str | None, offset: int, limit: int
) -> dict[str, Any]:
    await _project(session, project_id)
    query = select(Source).where(Source.project_id == project_id)
    if q:
        like = f"%{q.strip()}%"
        query = query.where(or_(Source.title.ilike(like), Source.original_url.ilike(like)))
    total = await session.scalar(select(func.count()).select_from(query.subquery()))
    rows = list(
        await session.scalars(
            query.order_by(Source.retrieved_at.desc()).offset(offset).limit(min(limit, 200))
        )
    )
    ids = [s.id for s in rows]
    versions = dict(
        (sid, n)
        for sid, n in await session.execute(
            select(AcquisitionDocument.source_id, func.count())
            .where(AcquisitionDocument.source_id.in_(ids))
            .group_by(AcquisitionDocument.source_id)
        )
    )
    verified = dict(
        (sid, n)
        for sid, n in await session.execute(
            select(Evidence.source_id, func.count())
            .where(Evidence.source_id.in_(ids), Evidence.verification_status == "verified")
            .group_by(Evidence.source_id)
        )
    )
    return {
        "total": total or 0,
        "items": [
            {
                "id": str(s.id),
                "title": s.title,
                "url": s.original_url,
                "canonical_url": s.canonical_url,
                "publisher": s.publisher,
                "published_at": s.published_at,
                "retrieved_at": _iso(s.retrieved_at),
                "retrieval_status": s.retrieval_status,
                "license_constraints": s.license_constraints,
                "versions": versions.get(s.id, 0),
                "verified_evidence": verified.get(s.id, 0),
                "aliases": (s.provenance or {}).get("aliases") or [],
            }
            for s in rows
        ],
    }


async def knowledge_gaps(
    session: AsyncSession, project_id: uuid.UUID, *, include_closed: bool = False
) -> list[dict[str, Any]]:
    """Latest plan gaps, optionally including its retained resolution history."""
    from research_engine.pipeline.work import DISPOSITIONS

    await _project(session, project_id)
    out = []
    for task in await session.scalars(
        select(ResearchTask)
        .where(ResearchTask.project_id == project_id, ResearchTask.reason == "investigation")
        .order_by(ResearchTask.created_at)
    ):
        run = await session.scalar(
            select(ResearchRun)
            .where(
                ResearchRun.project_id == project_id,
                ResearchRun.settings["investigation_task"].astext == str(task.id),
                ResearchRun.settings.has_key("plan"),
            )
            .order_by(ResearchRun.started_at.desc())
            .limit(1)
        )
        active = _gaps(run)["gaps"]
        if include_closed and run:
            plan = (run.settings or {}).get("plan") or {}
            # A resolved gap can reopen. Its active record always wins.
            resolved = {g["id"]: g for g in plan.get("resolved") or [] if g.get("id")}
            for gap in active:
                resolved.pop(gap["id"], None)
            for gap in resolved.values():
                out.append(
                    {
                        "id": gap["id"],
                        "criterion_id": gap.get("criterion_id"),
                        "text": gap.get("text", ""),
                        "status": "closed",
                        "attempts": None,
                        "evidence": None,
                        "worked": None,
                        "disposition": None,
                        "reason": None,
                        "queued_searches": [],
                        "queued_links": [],
                        "investigation_id": str(task.id),
                        "investigation": task.text,
                    }
                )
        for gap in active:
            disposition = gap["disposition"]
            if gap["status"] == "open" and disposition in DISPOSITIONS:
                gap["status"] = DISPOSITIONS[disposition].value
            out.append({**gap, "investigation_id": str(task.id), "investigation": task.text})
    return out


async def conflicts(session: AsyncSession, project_id: uuid.UUID) -> dict[str, Any]:
    def rows(model: Any) -> Select[Any]:
        return select(model).where(model.project_id == project_id).order_by(model.created_at)

    return {
        "contradictions": [
            {"id": str(r.id), "text": r.text, "status": r.status, "details": r.details}
            for r in await session.scalars(rows(Contradiction))
        ],
        "assumptions": [
            {"id": str(r.id), "text": r.text, "status": r.status, "details": r.details}
            for r in await session.scalars(rows(Assumption))
        ],
        "rejected_evidence": await session.scalar(
            select(func.count()).where(
                Evidence.project_id == project_id, Evidence.verification_status == "rejected"
            )
        ),
    }


# --------------------------------------------------------------------------- runs


async def runs(
    session: AsyncSession,
    project_id: uuid.UUID | None = None,
    *,
    active_only: bool = False,
    limit: int = 200,
) -> list[dict[str, Any]]:
    query = select(ResearchRun, ResearchProject.name).join(
        ResearchProject, ResearchProject.id == ResearchRun.project_id
    )
    if project_id is not None:
        query = query.where(ResearchRun.project_id == project_id)
    if active_only:
        query = query.where(ResearchRun.status.in_(LIVE))
    rows = list(await session.execute(query.order_by(ResearchRun.started_at.desc()).limit(limit)))
    ids = [r.id for r, _ in rows]
    spend = await _spend_by_run(session, project_id)
    dispatches: dict[uuid.UUID, Counter[str]] = defaultdict(Counter)
    last: dict[uuid.UUID, Any] = {}
    for run_id, status, count, latest in await session.execute(
        select(
            AgentExecution.run_id,
            AgentExecution.status,
            func.count(),
            func.max(AgentExecution.updated_at),
        )
        .where(AgentExecution.run_id.in_(ids))
        .group_by(AgentExecution.run_id, AgentExecution.status)
    ):
        dispatches[run_id][status] += count
        last[run_id] = max(filter(None, [last.get(run_id), latest]))
    project_tasks = await _investigation_tasks(session, {r.project_id for r, _ in rows})
    named, _ = _adoptions(project_tasks)
    tasks = {str(t.id): t.text for t in project_tasks}
    titles: dict[str, str | None] = {}
    for project in await session.scalars(
        select(ResearchProject).where(ResearchProject.id.in_({r.project_id for r, _ in rows}))
    ):
        plan_titles = await _plan_titles(session, project)
        titles.update(
            (str(t.id), _title(t, plan_titles)[0])
            for t in project_tasks
            if t.project_id == project.id
        )
    jobs = {
        j.run_id: j
        for j in await session.scalars(
            select(ExecutionJob)
            .where(ExecutionJob.run_id.in_(ids))
            .order_by(ExecutionJob.created_at)
        )
    }
    now = await session.scalar(select(func.now()))
    out = []
    for run, name in rows:
        settings = run.settings or {}
        job = jobs.get(run.id)
        brief_limits = (job.request.get("brief") or {}).get("limits") if job else None
        out.append(
            {
                "id": str(run.id),
                "project_id": str(run.project_id),
                "project": name,
                "kind": run_kind(run),
                "investigation_id": _investigation_of(run, named),
                "investigation": tasks.get(_investigation_of(run, named) or ""),
                "investigation_title": titles.get(_investigation_of(run, named) or ""),
                "question": settings.get("question"),
                "status": run.status,
                "state": run_state(run, now),
                "owner_live": _owner_live(run, now),
                "mode": run.mode,
                "stop_reason": run.stop_reason,
                "round": run.wave,
                "active_seconds": run.active_seconds,
                "started_at": _iso(run.started_at),
                "ended_at": _iso(run.ended_at),
                "last_activity": _iso(last.get(run.id)),
                "dispatches": dict(dispatches.get(run.id, {})),
                "spend": _spend(spend.get(run.id)),
                "limits": brief_limits,
                "coverage": (settings.get("outcome") or {}).get("coverage"),
                "programme_run": settings.get("programme_run"),
                "job": _job(job) if job else None,
            }
        )
    return out


def _job(job: ExecutionJob) -> dict[str, Any]:
    return {
        "id": str(job.id),
        "project_id": str(job.project_id),
        "kind": job.kind,
        "status": job.status,
        "run_id": str(job.run_id) if job.run_id else None,
        "plan_id": str(job.plan_id) if job.plan_id else None,
        "item_key": job.item_key,
        "sequence_id": str(job.sequence_id) if job.sequence_id else None,
        "cancel_requested": job.cancel_requested,
        "created_at": _iso(job.created_at),
        "started_at": _iso(job.started_at),
        "ended_at": _iso(job.ended_at),
        "lease_expires_at": _iso(job.expires_at),
        "error": job.error,
        "result": job.result or {},
        "authority": {k: v for k, v in (job.authority or {}).items() if k != "fingerprint"},
        "question": ((job.request or {}).get("brief") or {}).get("question"),
    }


async def jobs(
    session: AsyncSession, project_id: uuid.UUID | None = None, limit: int = 100
) -> list[dict[str, Any]]:
    query = select(ExecutionJob)
    if project_id is not None:
        query = query.where(ExecutionJob.project_id == project_id)
    rows = list(await session.scalars(query.order_by(ExecutionJob.created_at.desc()).limit(limit)))
    names = dict(
        (p.id, p.name)
        for p in await session.scalars(
            select(ResearchProject).where(ResearchProject.id.in_({j.project_id for j in rows}))
        )
    )
    return [{**_job(j), "project": names.get(j.project_id)} for j in rows]


async def run(
    session: AsyncSession, run_id: uuid.UUID, artifact_dir: Path | None
) -> dict[str, Any]:
    found = (
        await session.execute(
            select(ResearchRun, ResearchProject.name)
            .join(ResearchProject, ResearchProject.id == ResearchRun.project_id)
            .where(ResearchRun.id == run_id)
        )
    ).one_or_none()
    if found is None:
        raise LookupError(f"No run {run_id}")
    row, name = found
    listed = await runs(session, row.project_id, limit=100000)
    summary = next(r for r in listed if r["id"] == str(row.id))
    settings = row.settings or {}
    outcome = dict(settings.get("outcome") or {})
    for heavy in ("report_markdown", "summary_markdown", "dossier_markdown"):
        outcome.pop(heavy, None)
    usage = {
        u.operation_key: u
        for u in await session.scalars(select(UsageRecord).where(UsageRecord.run_id == row.id))
    }
    dispatches = []
    for d in await session.scalars(
        select(AgentExecution)
        .where(AgentExecution.run_id == row.id)
        .order_by(AgentExecution.created_at)
    ):
        out = d.output or {}
        charge = usage.get(d.operation_key)
        dispatches.append(
            {
                "id": str(d.id),
                "agent": d.agent,
                "status": d.status,
                "provider": d.provider,
                "model": d.model,
                "operation_key": d.operation_key,
                "created_at": _iso(d.created_at),
                "updated_at": _iso(d.updated_at),
                "duration_seconds": d.duration_seconds,
                "retry_count": d.retry_count,
                "error": d.error,
                "bound_usd": out.get("bound_usd"),
                "usable": out.get("usable"),
                "rejected": out.get("rejected") or [],
                "late_receipt": out.get("late_receipt"),
                "meta": {
                    k: v
                    for k, v in out.items()
                    if k not in {"text", "identity", "bound_usd", "usable", "rejected"}
                    and not isinstance(v, (dict, list))
                },
                "has_response": bool(out.get("text")),
                "cost": str(charge.cost) if charge else None,
                "cost_kind": charge.cost_kind if charge else None,
                "input_tokens": charge.input_tokens if charge else None,
                "output_tokens": charge.output_tokens if charge else None,
            }
        )
    events = [
        {"event": e.event, "at": _iso(e.created_at), "actor": e.actor, "details": e.details}
        for e in await session.scalars(
            select(AuditEvent).where(AuditEvent.run_id == row.id).order_by(AuditEvent.created_at)
        )
    ]
    children = [c for c in listed if c.get("programme_run") == str(row.id)]
    job_rows = [
        _job(j)
        for j in await session.scalars(
            select(ExecutionJob)
            .where(ExecutionJob.run_id == row.id)
            .order_by(ExecutionJob.created_at)
        )
    ]
    return {
        **summary,
        "fingerprint": row.config_hash,
        "criteria_keys": settings.get("criteria") or {},
        "outcome": outcome or None,
        "research": settings.get("research"),
        "plan": _gaps(row) if settings.get("plan") else None,
        "current_child": settings.get("current_child"),
        "children_done": settings.get("children_done") or [],
        "children": children,
        "parent_run": settings.get("parent_run"),
        "files": report_files(artifact_dir, row.id),
        "dispatches_detail": dispatches,
        "searches": [e for e in events if e["event"] == "search_outcome"],
        "events": [e for e in events if e["event"] != "search_outcome"],
        "jobs": job_rows,
        "owner": row.owner,
        "owner_expires_at": _iso(row.owner_expires_at),
        "project": name,
    }


async def dispatch_response(session: AsyncSession, dispatch_id: uuid.UUID) -> dict[str, Any]:
    """A dispatch's stored response text (model output is untrusted text)."""
    row = await session.get(AgentExecution, dispatch_id)
    if row is None:
        raise LookupError(f"No dispatch {dispatch_id}")
    return {"id": str(row.id), "text": (row.output or {}).get("text")}


# --------------------------------------------------------------------------- resources


async def resources(session: AsyncSession, project_id: uuid.UUID) -> dict[str, Any]:
    """Recorded usage, each row counted once. Programme totals follow child lineage;
    nothing is estimated where a record is missing."""
    project = await _project(session, project_id)
    usage = list(
        await session.scalars(select(UsageRecord).where(UsageRecord.project_id == project_id))
    )
    agents = dict(
        (key, agent)
        for key, agent in await session.execute(
            select(AgentExecution.operation_key, AgentExecution.agent).where(
                AgentExecution.project_id == project_id
            )
        )
    )
    project_runs = {
        r.id: r
        for r in await session.scalars(
            select(ResearchRun).where(ResearchRun.project_id == project_id)
        )
    }
    by: dict[str, dict[str, Decimal]] = defaultdict(lambda: defaultdict(Decimal))
    total = {"reported": Decimal(0), "estimated": Decimal(0)}
    interrupted = Decimal(0)
    for u in usage:
        cost = Decimal(u.cost)
        kind = "reported" if u.cost_kind == "reported" else "estimated"
        total[kind] += cost
        if (u.details or {}).get("interrupted"):
            interrupted += cost
        run = project_runs.get(u.run_id)
        by["provider"][u.provider] += cost
        by["model"][u.model or "unrecorded"] += cost
        by["agent"][agents.get(u.operation_key, "unattributed")] += cost
        by["run_kind"][run_kind(run) if run else "unknown"] += cost
        by["cost_kind"][u.cost_kind] += cost
    per_run = await _spend_by_run(session, project_id)
    investigations_spend = []
    tasks = await _investigation_tasks(session, [project_id])
    linked = await _task_runs(session, project_id, tasks)
    plan_titles = await _plan_titles(session, project)
    for task in tasks:
        own = [r for r, _ in linked.get(str(task.id), [])]
        parents = {str(o.id) for o in own}
        # Children by lineage: a pipeline programme names its children's runs
        # ``programme_run``; earlier, adopted child runs name it ``parent_run``.
        child_runs = [
            r
            for r in project_runs.values()
            if (r.settings or {}).get("programme_run") in parents
            or (r.settings or {}).get("parent_run") in parents
        ]
        own_total = sum((sum(per_run.get(r.id, {}).values(), Decimal(0)) for r in own), Decimal(0))
        child_total = sum(
            (sum(per_run.get(r.id, {}).values(), Decimal(0)) for r in child_runs), Decimal(0)
        )
        investigations_spend.append(
            {
                "id": str(task.id),
                "title": _title(task, plan_titles)[0],
                "question": task.text,
                "role": task.provenance.get("role"),
                "runs": len(own),
                "own_usd": _usd(own_total),
                "children_usd": _usd(child_total),
                "programme_total_usd": _usd(own_total + child_total)
                if task.provenance.get("role") == "programme"
                else None,
            }
        )
    from research_engine.services.accounting import financial_summary

    try:
        summary = await financial_summary(session, project_id)
        summary.pop("entries", None)
    except Exception as error:  # legacy reconciliation is informative only
        summary = {"unavailable": type(error).__name__}
    return {
        "total_usd": _usd(total["reported"] + total["estimated"]),
        "reported_usd": _usd(total["reported"]),
        "estimated_usd": _usd(total["estimated"]),
        "interrupted_charges_usd": _usd(interrupted),
        "usage_rows": len(usage),
        "by": {
            k: {n: _usd(v) for n, v in sorted(d.items(), key=lambda x: -x[1])}
            for k, d in by.items()
        },
        "runs": [
            {
                "id": str(r.id),
                "kind": run_kind(r),
                "status": r.status,
                "started_at": _iso(r.started_at),
                "question": (r.settings or {}).get("question"),
                **_spend(per_run.get(r.id)),
            }
            for r in sorted(project_runs.values(), key=lambda r: r.started_at, reverse=True)
        ],
        "investigations": investigations_spend,
        "budget_summary": summary,
    }


# --------------------------------------------------------------------------- documents


async def documents(
    session: AsyncSession, project_id: uuid.UUID, artifact_dir: Path | None
) -> list[dict[str, Any]]:
    """Pipeline reports, summaries and dossiers of the project's runs, living
    programme summaries, and the project's historical document records."""
    project = await _project(session, project_id)
    tasks = await _investigation_tasks(session, [project_id])
    plan_titles = await _plan_titles(session, project)
    titles = {str(t.id): _title(t, plan_titles)[0] for t in tasks}
    execution: dict[uuid.UUID, tuple[str, int, bool]] = {}
    for task_id, linked in (await _task_runs(session, project_id, tasks)).items():
        for number, (r, adopted) in enumerate(linked, start=1):
            execution[r.id] = (task_id, number, adopted)
    out: list[dict[str, Any]] = []

    def entry(r: ResearchRun, **fields: Any) -> dict[str, Any]:
        task_id, number, adopted = execution.get(r.id, (None, None, False))
        return {
            "title": (r.settings or {}).get("question") or f"Run {r.id}",
            "run_id": str(r.id),
            "investigation_id": task_id,
            "investigation_title": titles.get(task_id or ""),
            "execution": number,
            "adopted": adopted,
            "run_kind": run_kind(r),
            "date": _iso(r.ended_at or r.started_at),
            "report_state": ((r.settings or {}).get("outcome") or {}).get("report"),
            **fields,
        }

    for r in await session.scalars(
        select(ResearchRun)
        .where(ResearchRun.project_id == project_id)
        .order_by(ResearchRun.started_at.desc())
    ):
        outcome = (r.settings or {}).get("outcome") or {}
        files = report_files(artifact_dir, r.id)
        for kind, name in files.items():
            out.append(entry(r, id=f"pipeline:{name}", type=kind, available=True))
        if outcome and "report" not in files and run_kind(r) != "planning":
            out.append(
                entry(
                    r,
                    id=f"stored:{r.id}",
                    type="report",
                    available=bool(outcome.get("report_markdown")),
                    note="Read from the run's stored outcome; no artifact file was found",
                )
            )
    for task in tasks:
        if task.parent_id is not None:
            continue
        name = f"programme-{task.id}.md"
        if artifact_dir is not None and (artifact_dir / "pipeline" / name).is_file():
            out.append(
                {
                    "id": f"pipeline:{name}",
                    "type": "programme_summary",
                    "title": task.text,
                    "run_id": None,
                    "investigation_id": str(task.id),
                    "investigation_title": titles.get(str(task.id)),
                    "execution": None,
                    "adopted": False,
                    "run_kind": None,
                    "date": _iso(task.updated_at),
                    "report_state": None,
                    "available": True,
                }
            )
    from research_engine.db.models import Artifact

    for a in await session.scalars(
        select(Artifact)
        .where(Artifact.project_id == project_id)
        .order_by(Artifact.created_at.desc())
    ):
        out.append(
            {
                "id": f"artifact:{a.id}",
                "type": f"historical_{a.kind}",
                "title": Path(a.location).name,
                "run_id": str(a.run_id) if a.run_id else None,
                "investigation_id": None,
                "investigation_title": None,
                "execution": None,
                "adopted": False,
                "run_kind": None,
                "date": _iso(a.created_at),
                "report_state": None,
                "available": artifact_dir is not None
                and _within(artifact_dir, Path(a.location)) is not None,
                "note": "Historical record; generated by an earlier controller",
            }
        )
    return out


def _within(root: Path, candidate: Path) -> Path | None:
    """``candidate`` resolved inside ``root`` (relative paths are taken from it), or
    None: no path outside the artifact root is ever read."""
    base = root.resolve()
    path = (candidate if candidate.is_absolute() else base / candidate).resolve()
    if base != path and base not in path.parents:
        return None
    return path if path.is_file() else None


async def document(
    session: AsyncSession, project_id: uuid.UUID, doc_id: str, artifact_dir: Path | None
) -> dict[str, Any]:
    """Resolve a document id server-side; never from a browser-supplied path."""
    kind, _, ref = doc_id.partition(":")
    if kind == "pipeline" and artifact_dir is not None:
        listed = {d["id"]: d for d in await documents(session, project_id, artifact_dir)}
        if doc_id not in listed:
            raise LookupError("No such document in this project")
        path = _within(artifact_dir / "pipeline", Path(ref))
        if path is None:
            raise LookupError("The document file is missing")
        return {**listed[doc_id], "markdown": path.read_text(errors="replace")}
    if kind == "stored":
        row = await session.get(ResearchRun, uuid.UUID(ref))
        if row is None or row.project_id != project_id:
            raise LookupError("No such document in this project")
        outcome = (row.settings or {}).get("outcome") or {}
        return {
            "id": doc_id,
            "type": "report",
            "title": (row.settings or {}).get("question") or f"Run {row.id}",
            "run_id": str(row.id),
            "report_state": outcome.get("report"),
            "markdown": outcome.get("report_markdown") or "",
        }
    if kind == "artifact" and artifact_dir is not None:
        from research_engine.db.models import Artifact

        a = await session.get(Artifact, uuid.UUID(ref))
        if a is None or a.project_id != project_id:
            raise LookupError("No such document in this project")
        path = _within(artifact_dir, Path(a.location))
        if path is None or path.suffix.lower() not in {".md", ".txt", ".json"}:
            raise LookupError("The historical file is unavailable or not a text document")
        return {
            "id": doc_id,
            "type": f"historical_{a.kind}",
            "title": path.name,
            "run_id": str(a.run_id) if a.run_id else None,
            "report_state": None,
            "markdown": path.read_text(errors="replace"),
        }
    raise LookupError("No such document")


# --------------------------------------------------------------------------- overview


async def overview(
    session: AsyncSession,
    project_id: uuid.UUID,
    artifact_dir: Path | None,
    installation_rules: int = 0,
) -> dict[str, Any]:
    """The project at a glance, organised around four questions: what has been
    established, what remains unanswered, what is happening now, and what could be
    investigated next. Established and unanswered come from each criterion's latest
    recorded assessment; nothing here is generated."""
    project = await _project(session, project_id)
    ws = workspace_of(project)
    invs = await investigations(session, project_id)
    tasks = await _investigation_tasks(session, [project_id])
    plan_titles = await _plan_titles(session, project)
    criteria: Counter[str] = Counter()
    established: list[dict[str, Any]] = []
    unanswered: list[dict[str, Any]] = []
    continuations: list[dict[str, Any]] = []
    for task in tasks:
        title = _title(task, plan_titles)[0]
        base = {
            "investigation_id": str(task.id),
            "investigation_title": title,
            "investigation_question": task.text,
        }
        for state in await _criterion_view(session, project_id, task.provenance, []):
            criteria[state["status"]] += 1
            item = {
                **base,
                "criterion_id": state["id"],
                "title": state["title"],
                "text": state["text"],
                "status": state["status"],
                "assessed_at": state["assessed_at"],
            }
            if state["answer"] and state["status"] in {"answered", "sufficient", "partial"}:
                established.append(
                    {**item, "answer": state["answer"], "evidence": len(state["evidence_ids"])}
                )
            if state["status"] not in {"sufficient", "answered"}:
                unanswered.append({**item, "gaps": state["gaps"]})
        suggested = task.provenance.get("continuation_suggested") or []
        if suggested and task.status not in {"completed", "closed", "rejected"}:
            latest = suggested[-1]
            continuations.append(
                {
                    **base,
                    "reason": latest.get("reason"),
                    "at": latest.get("at"),
                    "times": len(suggested),
                }
            )
    established.sort(key=lambda c: c["status"] == "partial")
    approved = await session.scalar(
        select(ResearchPlan).where(
            ResearchPlan.project_id == project_id, ResearchPlan.status == "approved"
        )
    )
    drafts = await session.scalar(
        select(func.count()).where(
            ResearchPlan.project_id == project_id, ResearchPlan.status == "draft"
        )
    )
    next_items: list[dict[str, Any]] = []
    if approved is not None:
        from research_engine.workspace.plans import PlanContent, item_states

        content = {i.key: i for i in PlanContent.model_validate(approved.content).investigations}
        for state in await item_states(session, approved, ws):
            if state["eligible"] or state["job"]:
                planned = content[state["key"]]
                next_items.append(
                    {
                        **state,
                        "title": planned.title,
                        "question": planned.question,
                        "max_usd": str(planned.limits.max_usd),
                    }
                )
    all_gaps = await knowledge_gaps(session, project_id, include_closed=True)
    gaps = [g for g in all_gaps if g["status"] != "closed"]
    recent_runs = await runs(session, project_id, limit=6)
    active_runs = [r for r in recent_runs if r["status"] in LIVE]
    active_jobs = [
        j
        for j in await jobs(session, project_id, 50)
        if j["status"] in {"queued", "running", "paused"}
    ]
    outputs = await documents(session, project_id, artifact_dir)
    docs = [d for d in outputs if d["type"] in {"summary", "programme_summary"} and d["available"]][
        :6
    ]
    spend = await session.scalar(
        select(func.coalesce(func.sum(UsageRecord.cost), 0)).where(
            UsageRecord.project_id == project_id
        )
    )
    permissions = permissions_status(project, installation_rules)
    return {
        "project": {
            "id": str(project.id),
            "name": project.name,
            "description": project.description,
            "status": project.status,
            "created_at": _iso(project.created_at),
        },
        "workspace": ws.model_dump(mode="json"),
        "investigations": invs,
        "criteria": dict(criteria),
        "established": established,
        "unanswered": unanswered,
        "continuations": continuations,
        "ready_to_close": [
            {
                "investigation_id": i["id"],
                "investigation_title": i["title"],
                "investigation_question": i["question"],
            }
            for i in invs
            if i["ready_to_close"] and i["lifecycle"] not in {"completed", "closed"}
        ],
        "plan": (
            {
                "id": str(approved.id),
                "revision": approved.revision,
                "approved_at": _iso(approved.approved_at),
            }
            if approved is not None
            else None
        ),
        "draft_plans": drafts or 0,
        "next": next_items,
        "open_gaps": gaps[:12],
        "open_gap_count": len(gaps),
        "gap_status": dict(Counter(g["status"] for g in all_gaps)),
        "report_count": sum(d["type"] == "report" and d["available"] for d in outputs),
        "active_runs": active_runs,
        "active_jobs": active_jobs,
        "recent_runs": recent_runs,
        "documents": docs,
        "recorded_usd": _usd(spend),
        "notices": project_notices(
            project,
            tasks,
            sum(i["adopted_executions"] for i in invs),
            approved is not None,
            permissions,
        ),
    }


# --------------------------------------------------------------------------- review inbox


async def reviews(session: AsyncSession, project_id: uuid.UUID | None = None) -> dict[str, Any]:
    """What needs a person: proposals, blocked investigations, open authorisations,
    interrupted runs and jobs, paused plan executions, source-access blockers and
    integrity failures. Historical review rows are listed read-only."""

    def scoped(query: Select[Any], model: Any) -> Select[Any]:
        return query.where(model.project_id == project_id) if project_id else query

    names = {p.id: p.name for p in await session.scalars(select(ResearchProject))}
    items: list[dict[str, Any]] = []
    for task in await session.scalars(
        scoped(select(ResearchTask), ResearchTask).where(
            ResearchTask.reason == "investigation", ResearchTask.status == "blocked"
        )
    ):
        reason = task.provenance.get("blocked_reason") or "blocked"
        items.append(
            {
                "type": "proposal" if reason == "proposal" else f"blocked_{reason}",
                "project_id": str(task.project_id),
                "project": names.get(task.project_id),
                "investigation_id": str(task.id),
                "title": task.provenance.get("title") or task.text,
                "reason": (task.provenance.get("proposal") or {}).get("reason")
                if reason == "proposal"
                else reason,
                "context": task.provenance.get("proposal") or {},
                "actions": ["approve", "reject", "defer"]
                if reason == "proposal"
                else ["reopen", "defer", "close"],
            }
        )
    for task in await session.scalars(
        scoped(select(ResearchTask), ResearchTask).where(
            ResearchTask.reason == "investigation", ResearchTask.status.in_(("pending", "failed"))
        )
    ):
        if task.provenance.get("ready_to_close"):
            items.append(
                {
                    "type": "ready_to_close",
                    "project_id": str(task.project_id),
                    "project": names.get(task.project_id),
                    "investigation_id": str(task.id),
                    "title": task.provenance.get("title") or task.text,
                    "reason": f"Coverage {task.provenance.get('coverage')}; a person may close it",
                    "context": {},
                    "actions": ["close"],
                }
            )
    now = await session.scalar(select(func.now()))
    for r in await session.scalars(
        scoped(select(ResearchRun), ResearchRun).where(ResearchRun.status.in_(LIVE))
    ):
        if run_state(r, now) == "interrupted":
            items.append(
                {
                    "type": "interrupted_run",
                    "project_id": str(r.project_id),
                    "project": names.get(r.project_id),
                    "run_id": str(r.id),
                    "title": (r.settings or {}).get("question") or f"Run {r.id}",
                    "reason": "No live driver: resume it (same run, same brief) or cancel it",
                    "context": {"status": r.status, "round": r.wave},
                    "actions": ["resume", "cancel"],
                }
            )
    for r in await session.scalars(
        scoped(select(ResearchRun), ResearchRun).where(
            ResearchRun.settings["outcome"]["review_reason"].astext.is_not(None)
        )
    ):
        items.append(
            {
                "type": "integrity_failure",
                "project_id": str(r.project_id),
                "project": names.get(r.project_id),
                "run_id": str(r.id),
                "title": (r.settings or {}).get("question") or f"Run {r.id}",
                "reason": r.settings["outcome"]["review_reason"],
                "context": {"stop": r.stop_reason},
                "actions": [],
            }
        )
    for job in await session.scalars(
        scoped(select(ExecutionJob), ExecutionJob).where(
            ExecutionJob.status.in_(("interrupted", "paused"))
        )
    ):
        items.append(
            {
                "type": "paused_plan_execution" if job.kind == "sequence" else "interrupted_job",
                "project_id": str(job.project_id),
                "project": names.get(job.project_id),
                "job_id": str(job.id),
                "run_id": str(job.run_id) if job.run_id else None,
                "title": job.item_key or job.kind,
                "reason": job.error,
                "context": job.result or {},
                "actions": ["continue", "cancel"]
                if job.kind == "sequence"
                else ["resume", "cancel"],
            }
        )
    denied: Counter[tuple[uuid.UUID, str, str]] = Counter()
    for details, pid in await session.execute(
        scoped(select(AuditEvent.details, AuditEvent.project_id), AuditEvent).where(
            AuditEvent.event.in_(("source_denied", "source_unreadable"))
        )
    ):
        host = (
            (details.get("url") or "").split("/")[2]
            if "//" in (details.get("url") or "")
            else "unknown"
        )
        denied[(pid, host, (details.get("reason") or "")[:120])] += 1
    for (pid, host, reason), count in denied.most_common(30):
        items.append(
            {
                "type": "source_access",
                "project_id": str(pid),
                "project": names.get(pid),
                "title": host,
                "reason": reason,
                "context": {"occurrences": count},
                "actions": [],
            }
        )
    historical = [
        {
            "id": str(h.id),
            "project_id": str(h.project_id),
            "project": names.get(h.project_id),
            "review_key": h.review_key,
            "status": h.status,
            "reason": h.reason,
            "resolved_at": _iso(h.resolved_at),
        }
        for h in await session.scalars(
            scoped(select(HumanReview), HumanReview)
            .order_by(HumanReview.created_at.desc())
            .limit(100)
        )
    ]
    return {"items": items, "historical": historical}


# --------------------------------------------------------------------------- consolidation


async def consolidation(session: AsyncSession, project_id: uuid.UUID) -> dict[str, Any]:
    """A deterministic project inventory across investigations: each criterion's
    latest recorded answer and gaps, and the unique verified evidence behind them (a
    fact reused by several criteria is counted once). Not a synthesis."""
    project = await _project(session, project_id)
    plan_titles = await _plan_titles(session, project)
    out = []
    unique: set[str] = set()
    for task in await session.scalars(
        select(ResearchTask)
        .where(ResearchTask.project_id == project_id, ResearchTask.reason == "investigation")
        .order_by(ResearchTask.depth, ResearchTask.created_at)
    ):
        criteria = await _criterion_view(session, project_id, task.provenance, [])
        for c in criteria:
            unique.update(c["evidence_ids"])
        out.append(
            {
                "id": str(task.id),
                "title": _title(task, plan_titles)[0],
                "question": task.text,
                "role": task.provenance.get("role"),
                "lifecycle": task.status,
                "coverage": task.provenance.get("coverage", "not_assessed"),
                "criteria": criteria,
            }
        )
    verified = 0
    if unique:
        verified = (
            await session.scalar(
                select(func.count(func.distinct(Evidence.claim_id))).where(
                    Evidence.id.in_([uuid.UUID(e) for e in unique if _is_uuid(e)]),
                    Evidence.verification_status == "verified",
                )
            )
            or 0
        )
    notes = [
        {"at": _iso(e.created_at), "actor": e.actor, **e.details}
        for e in await session.scalars(
            select(AuditEvent)
            .where(AuditEvent.project_id == project_id, AuditEvent.event == "assessment_recorded")
            .order_by(AuditEvent.created_at.desc())
        )
    ]
    return {
        "objective": workspace_of(project).objective or project.description,
        "investigations": out,
        "unique_evidence_cited": len(unique),
        "unique_verified_claims_cited": verified,
        "assessments": notes,
        "synthesis_available": False,
        "synthesis_note": (
            "A consolidated narrative across separate investigations is not produced: "
            "the pipeline's synthesis covers one investigation (or one programme) at a "
            "time. Each investigation's own report and this inventory are shown instead."
        ),
    }
