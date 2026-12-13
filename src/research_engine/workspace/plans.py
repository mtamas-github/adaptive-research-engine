"""Project workspace settings and research plan revisions.

A plan revision proposes investigations, each of which becomes an ordinary standalone
pipeline brief. Approving a revision freezes it; it authorises no spending and starts
nothing. Each investigation's identity is the standalone investigation identity of
the brief it produces (question, criteria and scope), so continuing it continues the
same persistent investigation.
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from pydantic import ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from research_engine.config import Configuration
from research_engine.config_base import StrictModel
from research_engine.db.models import (
    AuditEvent,
    ExecutionJob,
    ResearchPlan,
    ResearchProject,
    ResearchRun,
    ResearchTask,
)
from research_engine.pipeline.brief import Criterion, Mode
from research_engine.pipeline.brief_file import DEFAULT_MODELS, brief_from_data
from research_engine.pipeline.corpus import criterion_key
from research_engine.pipeline.errors import ConfigError
from research_engine.pipeline.investigations import investigation_key

KEY = r"^[a-z0-9][a-z0-9-]{0,39}$"


class PlanModel(StrictModel):
    """Responses always carry every field, so the generated client types are exact."""

    model_config = ConfigDict(
        extra="forbid", allow_inf_nan=False, json_schema_serialization_defaults_required=True
    )


ItemStatus = Literal["proposed", "approved", "deferred", "rejected"]


class PlanCriterion(PlanModel):
    id: str = Field(min_length=1, max_length=40)
    text: str = Field(min_length=1, max_length=4000)


class PlanLimits(PlanModel):
    max_usd: Decimal = Field(default=Decimal("1"), gt=0)
    max_active_seconds: float = Field(default=1800, gt=0)
    max_rounds: int = Field(default=3, ge=1, le=12)


class PlanScope(PlanModel):
    jurisdiction: str | None = None
    languages: list[str] = Field(default_factory=lambda: ["en"], max_length=10)
    exclusions: list[str] = Field(default_factory=list, max_length=40)
    reference_date: str | None = None


class SourceDefaults(PlanModel):
    """Project source permissions inherited by every investigation. An investigation
    may narrow them (deny hosts), never widen them."""

    use_acquisition_permissions: bool = True
    open_web_default: bool = False
    permissions_file: str | None = None
    permitted_hosts: list[str] = Field(default_factory=list)
    denied_hosts: list[str] = Field(default_factory=list)


class Workspace(PlanModel):
    """The dashboard's project settings, kept in ``projects.settings["workspace"]``."""

    objective: str = Field(default="", max_length=8000)
    background: str = Field(default="", max_length=20000)
    scope: PlanScope = Field(default_factory=PlanScope)
    constraints: str = Field(default="", max_length=8000)
    envelope_usd: Decimal | None = Field(default=None, gt=0)
    profile: str | None = None
    sources: SourceDefaults = Field(default_factory=SourceDefaults)
    default_limits: PlanLimits = Field(default_factory=PlanLimits)


class PlanItem(PlanModel):
    key: str = Field(pattern=KEY)
    title: str = Field(min_length=1, max_length=200)
    question: str = Field(min_length=1, max_length=4000)
    purpose: str = Field(default="", max_length=4000)
    criteria: list[PlanCriterion] = Field(default_factory=list, max_length=40)
    coverage_target: str = Field(default="", max_length=2000)
    jurisdiction: str | None = None
    languages: list[str] | None = None
    exclusions: list[str] = Field(default_factory=list, max_length=40)
    permitted_hosts: list[str] = Field(default_factory=list, max_length=50)
    denied_hosts: list[str] = Field(default_factory=list, max_length=200)
    known_urls: list[str] = Field(default_factory=list, max_length=50)
    depends_on: list[str] = Field(default_factory=list, max_length=20)
    expected_inputs: str = Field(default="", max_length=4000)
    carry_forward: str = Field(default="", max_length=4000)
    mode: Mode = Mode.FULL
    limits: PlanLimits = Field(default_factory=PlanLimits)
    models: dict[str, str] = Field(default_factory=dict)
    deliverable: str = Field(default="", max_length=2000)
    rationale: str = Field(default="", max_length=4000)
    assumptions: list[str] = Field(default_factory=list, max_length=20)
    blockers: list[str] = Field(default_factory=list, max_length=20)
    human_inquiry: list[str] = Field(default_factory=list, max_length=20)
    status: ItemStatus = "proposed"

    @field_validator("permitted_hosts", "denied_hosts")
    @classmethod
    def _hosts(cls, hosts: list[str]) -> list[str]:
        return sorted({h.strip().lower() for h in hosts if h.strip()})


class PlanContent(PlanModel):
    objective: str = Field(default="", max_length=8000)
    background: str = Field(default="", max_length=20000)
    scope: PlanScope = Field(default_factory=PlanScope)
    constraints: str = Field(default="", max_length=8000)
    approach: str = Field(default="", max_length=8000)
    coverage: str = Field(default="", max_length=8000)
    synthesis_scope: str = Field(default="", max_length=4000)
    envelope_usd: Decimal | None = Field(default=None, gt=0)
    investigations: list[PlanItem] = Field(default_factory=list, max_length=20)


class Issue(PlanModel):
    level: Literal["blocker", "warning"]
    item: str | None = None
    field: str
    message: str


def _now() -> datetime:
    return datetime.now(UTC)


def workspace_of(project: ResearchProject) -> Workspace:
    try:
        return Workspace.model_validate((project.settings or {}).get("workspace") or {})
    except ValidationError:
        return Workspace()


# --------------------------------------------------------------------------- briefs


def brief_data(project_id: uuid.UUID, workspace: Workspace, item: PlanItem) -> dict[str, Any]:
    """The pipeline brief (``pipeline run`` YAML data) for one plan investigation."""
    sources = workspace.sources
    return {
        "project_id": str(project_id),
        "question": item.question,
        "criteria": [{"id": c.id, "text": c.text} for c in item.criteria],
        "required_languages": list(item.languages or workspace.scope.languages),
        "jurisdiction": item.jurisdiction or workspace.scope.jurisdiction,
        "mode": item.mode.value,
        "sources": {
            "use_acquisition_permissions": sources.use_acquisition_permissions,
            "open_web_default": sources.open_web_default,
            **({"permissions_file": sources.permissions_file} if sources.permissions_file else {}),
            "permitted_hosts": item.permitted_hosts,
            "denied_hosts": sorted({*sources.denied_hosts, *item.denied_hosts}),
        },
        "known_urls": list(item.known_urls),
        "limits": {
            "max_usd": str(item.limits.max_usd),
            "max_active_seconds": item.limits.max_active_seconds,
            "max_rounds": item.limits.max_rounds,
        },
        "models": dict(item.models),
    }


def identity(data: dict[str, Any]) -> str:
    """The standalone investigation identity of a brief (as ``open_standalone``)."""
    criteria = [Criterion(c["id"], c["text"]) for c in data["criteria"]]
    return investigation_key(
        role="standalone",
        parent=None,
        question=data["question"],
        criterion_keys=(criterion_key(c) for c in criteria),
        jurisdiction=data.get("jurisdiction"),
        languages=tuple(data.get("required_languages") or ()),
    )


def check_brief(data: dict[str, Any], config: Configuration, anchor: Path) -> str | None:
    """None when the pipeline accepts the brief; otherwise why not."""
    try:
        brief_from_data(data, anchor, config)
    except (ConfigError, ValidationError, ValueError, OSError) as error:
        return str(error).splitlines()[0][:500]
    return None


# --------------------------------------------------------------------------- validation


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 3}


def _cycle(items: list[PlanItem]) -> list[str] | None:
    graph = {i.key: [d for d in i.depends_on if d != i.key] for i in items}
    state: dict[str, int] = {}
    path: list[str] = []

    def visit(key: str) -> list[str] | None:
        state[key] = 1
        path.append(key)
        for nxt in graph.get(key, []):
            if state.get(nxt) == 1:
                return path[path.index(nxt) :] + [nxt]
            if nxt in graph and state.get(nxt) is None:
                found = visit(nxt)
                if found:
                    return found
        path.pop()
        state[key] = 2
        return None

    for key in graph:
        if state.get(key) is None:
            found = visit(key)
            if found:
                return found
    return None


def validate(
    content: PlanContent,
    project_id: uuid.UUID,
    workspace: Workspace,
    config: Configuration,
    anchor: Path,
) -> list[Issue]:
    """Blockers make a revision unapprovable; warnings are for the person to weigh.
    Semantic concerns are flagged, never resolved by inventing anything."""
    issues: list[Issue] = []

    def add(level: Literal["blocker", "warning"], item: str | None, field: str, msg: str) -> None:
        issues.append(Issue(level=level, item=item, field=field, message=msg))

    items = content.investigations
    active = [i for i in items if i.status not in {"deferred", "rejected"}]
    if not active:
        add("blocker", None, "investigations", "The plan has no investigation to approve")
    keys = [i.key for i in items]
    for key in sorted({k for k in keys if keys.count(k) > 1}):
        add("blocker", key, "key", f"Investigation key {key!r} is used more than once")
    by_key = {i.key: i for i in items}
    for item in items:
        for dep in item.depends_on:
            if dep == item.key:
                add("blocker", item.key, "depends_on", "An investigation cannot depend on itself")
            elif dep not in by_key:
                add("blocker", item.key, "depends_on", f"Unknown prerequisite {dep!r}")
            elif item.status not in {"deferred", "rejected"} and by_key[dep].status in {
                "deferred",
                "rejected",
            }:
                add(
                    "warning",
                    item.key,
                    "depends_on",
                    f"Prerequisite {dep!r} is {by_key[dep].status}; it will not become eligible",
                )
    cycle = _cycle(items)
    if cycle:
        add("blocker", cycle[0], "depends_on", "Prerequisites form a cycle: " + " → ".join(cycle))
    allowed_hosts = set(workspace.sources.permitted_hosts)
    for item in items:
        if not item.criteria:
            add("blocker", item.key, "criteria", "At least one acceptance criterion is required")
        ids = [c.id for c in item.criteria]
        if len(set(ids)) != len(ids):
            add("blocker", item.key, "criteria", "Criterion ids must be unique")
        texts = [c.text.strip().lower() for c in item.criteria]
        if len(set(texts)) != len(texts):
            add("warning", item.key, "criteria", "Two criteria have the same text")
        if len(item.criteria) > 8:
            add("warning", item.key, "criteria", "More than 8 criteria: the scope may be too broad")
        if len(item.question) > 600:
            add("warning", item.key, "question", "A long question may be too broad to answer")
        widened = sorted(set(item.permitted_hosts) - allowed_hosts)
        if widened:
            add(
                "blocker",
                item.key,
                "permitted_hosts",
                "Widens the project's source permissions: " + ", ".join(widened),
            )
        if (
            item.jurisdiction
            and workspace.scope.jurisdiction
            and (item.jurisdiction.strip().lower() != workspace.scope.jurisdiction.strip().lower())
        ):
            add("warning", item.key, "jurisdiction", "Differs from the project's jurisdiction")
        if item.languages and not set(item.languages) <= set(workspace.scope.languages):
            add("warning", item.key, "languages", "Adds languages outside the project's scope")
        unknown_roles = set(item.models) - set(DEFAULT_MODELS)
        if unknown_roles:
            add("blocker", item.key, "models", f"Unknown roles: {sorted(unknown_roles)}")
        for role, name in item.models.items():
            if name not in config.models:
                add("blocker", item.key, "models", f"No model profile {name!r} for {role}")
        if item.criteria and not unknown_roles:
            problem = check_brief(brief_data(project_id, workspace, item), config, anchor)
            if problem:
                add("blocker", item.key, "brief", problem)
    for a_index, a in enumerate(active):
        for b in active[a_index + 1 :]:
            wa, wb = _words(a.question), _words(b.question)
            if wa and wb and len(wa & wb) / len(wa | wb) >= 0.75:
                add("warning", b.key, "question", f"Very similar to {a.key!r}")
    total = sum((i.limits.max_usd for i in active), Decimal(0))
    envelope = content.envelope_usd or workspace.envelope_usd
    if envelope is not None and total > envelope:
        add(
            "warning",
            None,
            "envelope_usd",
            f"Investigation caps total ${total}, above the ${envelope} envelope",
        )
    return issues


# --------------------------------------------------------------------------- revisions


async def _plan(session: AsyncSession, plan_id: uuid.UUID, lock: bool = False) -> ResearchPlan:
    plan = await session.get(ResearchPlan, plan_id, with_for_update=lock)
    if plan is None:
        raise ConfigError(f"No plan {plan_id}")
    return plan


async def create_revision(
    session: AsyncSession,
    project_id: uuid.UUID,
    content: PlanContent | None = None,
    based_on: uuid.UUID | None = None,
) -> ResearchPlan:
    """A new draft: empty (seeded from the workspace), given, or a copy of an earlier
    revision to amend. Earlier revisions are never changed."""
    project = await session.get(ResearchProject, project_id, with_for_update=True)
    if project is None:
        raise ConfigError(f"No project {project_id}")
    if based_on is not None:
        earlier = await _plan(session, based_on)
        if earlier.project_id != project_id:
            raise ConfigError("The earlier revision belongs to another project")
        content = content or PlanContent.model_validate(earlier.content)
    if content is None:
        ws = workspace_of(project)
        content = PlanContent(
            objective=ws.objective or project.description,
            background=ws.background,
            scope=ws.scope,
            constraints=ws.constraints,
            envelope_usd=ws.envelope_usd,
        )
    latest = await session.scalar(
        select(func.max(ResearchPlan.revision)).where(ResearchPlan.project_id == project_id)
    )
    plan = ResearchPlan(
        project_id=project_id,
        revision=(latest or 0) + 1,
        status="draft",
        content=content.model_dump(mode="json"),
        based_on=based_on,
    )
    session.add(plan)
    await session.flush()
    return plan


async def update_draft(
    session: AsyncSession, plan_id: uuid.UUID, content: PlanContent, version: int | None = None
) -> ResearchPlan:
    plan = await _plan(session, plan_id, lock=True)
    if plan.status != "draft":
        raise ConfigError(f"Revision {plan.revision} is {plan.status}; amend it as a new revision")
    if version is not None and plan.version != version:
        raise ConfigError("The draft changed meanwhile; reload it before saving")
    plan.content = content.model_dump(mode="json")
    plan.version += 1
    return plan


async def approve(
    session: AsyncSession,
    plan_id: uuid.UUID,
    config: Configuration,
    anchor: Path,
    actor: str = "human",
) -> ResearchPlan:
    """Freeze a draft. Refused while it has blockers. The previously approved
    revision is superseded. Nothing is run and no spending is authorised."""
    plan = await _plan(session, plan_id, lock=True)
    if plan.status != "draft":
        raise ConfigError(f"Revision {plan.revision} is {plan.status}, not a draft")
    project = await session.get(ResearchProject, plan.project_id)
    assert project is not None
    content = PlanContent.model_validate(plan.content)
    blockers = [
        i
        for i in validate(content, plan.project_id, workspace_of(project), config, anchor)
        if i.level == "blocker"
    ]
    if blockers:
        raise ConfigError(
            "The plan has blockers: "
            + "; ".join(f"{b.item or 'plan'}: {b.message}" for b in blockers[:5])
        )
    for item in content.investigations:
        if item.status == "proposed":
            item.status = "approved"
    await session.execute(
        update(ResearchPlan)
        .where(ResearchPlan.project_id == plan.project_id, ResearchPlan.status == "approved")
        .values(status="superseded")
    )
    await session.flush()
    plan.content = content.model_dump(mode="json")
    plan.status, plan.approved_at, plan.approved_by = "approved", _now(), actor
    plan.version += 1
    session.add(
        AuditEvent(
            project_id=plan.project_id,
            actor=actor,
            event="plan_approved",
            details={"plan_id": str(plan.id), "revision": plan.revision},
        )
    )
    return plan


async def discard(session: AsyncSession, plan_id: uuid.UUID) -> ResearchPlan:
    plan = await _plan(session, plan_id, lock=True)
    if plan.status != "draft":
        raise ConfigError("Only a draft can be discarded")
    plan.status = "discarded"
    plan.version += 1
    return plan


async def accept_prerequisite(
    session: AsyncSession, plan_id: uuid.UUID, item_key: str, note: str, actor: str = "human"
) -> None:
    """A person accepts an investigation's current (perhaps partial) result as enough
    for the investigations that depend on it. Recorded, never inferred."""
    plan = await _plan(session, plan_id)
    content = PlanContent.model_validate(plan.content)
    if item_key not in {i.key for i in content.investigations}:
        raise ConfigError(f"No investigation {item_key!r} in this plan")
    session.add(
        AuditEvent(
            project_id=plan.project_id,
            actor=actor,
            event="prerequisite_accepted",
            details={"plan_id": str(plan.id), "item": item_key, "note": note[:2000]},
        )
    )


# --------------------------------------------------------------------------- progress


async def item_states(
    session: AsyncSession, plan: ResearchPlan, workspace: Workspace
) -> list[dict[str, Any]]:
    """For each investigation of a revision: its persistent investigation (when it has
    run), latest execution, queued or running job, and whether it may run next.

    A prerequisite is met only when its investigation's coverage is ``sufficient``
    or a person accepted its result; exhaustion or a resource stop is not enough."""
    content = PlanContent.model_validate(plan.content)
    accepted = {
        e["item"]
        for e in await session.scalars(
            select(AuditEvent.details).where(
                AuditEvent.project_id == plan.project_id,
                AuditEvent.event == "prerequisite_accepted",
                AuditEvent.details["plan_id"].astext == str(plan.id),
            )
        )
    }
    jobs = list(
        await session.scalars(
            select(ExecutionJob)
            .where(ExecutionJob.project_id == plan.project_id, ExecutionJob.plan_id == plan.id)
            .order_by(ExecutionJob.created_at)
        )
    )
    states: dict[str, dict[str, Any]] = {}
    for item in content.investigations:
        data = brief_data(plan.project_id, workspace, item)
        task = await session.scalar(
            select(ResearchTask).where(
                ResearchTask.project_id == plan.project_id,
                ResearchTask.canonical_key == identity(data),
            )
        )
        run = None
        if task is not None:
            run = await session.scalar(
                select(ResearchRun)
                .where(
                    ResearchRun.project_id == plan.project_id,
                    ResearchRun.settings["investigation_task"].astext == str(task.id),
                )
                .order_by(ResearchRun.started_at.desc())
                .limit(1)
            )
        mine = [j for j in jobs if j.item_key == item.key]
        pending = next((j for j in mine if j.status in {"queued", "running"}), None)
        coverage = (task.provenance.get("coverage") if task is not None else None) or (
            "not_assessed"
        )
        states[item.key] = {
            "key": item.key,
            "status": item.status,
            "investigation_id": str(task.id) if task is not None else None,
            "lifecycle": task.status if task is not None else None,
            "coverage": coverage,
            "latest_run": (
                {
                    "id": str(run.id),
                    "status": run.status,
                    "stop_reason": run.stop_reason,
                    "started_at": run.started_at.isoformat(),
                }
                if run is not None
                else None
            ),
            "job": (
                {"id": str(pending.id), "status": pending.status, "kind": pending.kind}
                if pending is not None
                else None
            ),
            "accepted": item.key in accepted,
            "met": coverage == "sufficient" or item.key in accepted,
        }
    for item in content.investigations:
        state = states[item.key]
        unmet = [d for d in item.depends_on if d in states and not states[d]["met"]]
        state["unmet_prerequisites"] = unmet
        reasons = []
        if plan.status != "approved":
            reasons.append("the revision is not approved")
        if item.status != "approved":
            reasons.append(f"the investigation is {item.status}")
        if unmet:
            reasons.append("prerequisites not met: " + ", ".join(unmet))
        if state["job"] is not None:
            reasons.append(f"a job is {state['job']['status']}")
        if state["lifecycle"] in {"running", "blocked", "cancelled", "completed", "deferred"}:
            reasons.append(f"the investigation is {state['lifecycle']}")
        state["eligible"] = not reasons
        state["reasons"] = reasons
    return [states[i.key] for i in content.investigations]
