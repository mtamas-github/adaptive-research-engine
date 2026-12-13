"""Bounded AI-assisted drafting of a project research plan (upfront planning).

One structured model call (plus at most one correction) proposes investigations for
a draft revision. It searches nothing, runs nothing and starts no child. It is metered
like every pipeline dispatch: a short ``planning`` run row owns the call, the ledger
admits it within the person's explicit cap, and the dispatch and its receipt are
recorded in ``agent_executions`` and ``usage``.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import Field
from sqlalchemy import select

from research_engine.config import ModelProfile
from research_engine.config_base import StrictModel
from research_engine.db.models import ResearchPlan, ResearchProject, ResearchRun, ResearchTask
from research_engine.db.session import Database
from research_engine.pipeline.boundary import ModelPort
from research_engine.pipeline.brief import Limits, Mode
from research_engine.pipeline.caller import Caller, Validation, digest
from research_engine.pipeline.errors import ConfigError, EngineError, RunRefused
from research_engine.pipeline.investigations import cancel as cancel_run
from research_engine.pipeline.ledger import Ledger, Purpose, Totals
from research_engine.pipeline.repository import LEASE, Repository, RunState
from research_engine.workspace.plans import (
    PlanContent,
    PlanCriterion,
    PlanItem,
    PlanLimits,
    workspace_of,
)

PROMPT = """You draft a research plan: a small set of bounded factual investigations that
together establish what a person needs to know about their objective.

Rules:
- Propose investigations, not findings. Never state facts as established; you have
  searched nothing. Existing project knowledge in the request is context only.
- Each investigation asks one bounded, answerable factual question with 2-6 explicit,
  checkable acceptance criteria. Prefer representative coverage over exhaustive lists.
- Prefer few investigations: one for a simple question, two or three for a broad one.
  Never more than the request's maximum.
- Order investigations so that one whose result could make others unnecessary (for
  example a regulatory or eligibility constraint) comes first. Name a prerequisite in
  depends_on only when an investigation genuinely needs another's result.
- Stay within the stated scope, jurisdiction and languages. Never widen source access.
- Suggest a cap in USD within the request's suggested range; it is a suggestion, not
  an approved budget.
- Record assumptions, likely blockers, and questions only a direct human inquiry can
  answer (for example private pricing), instead of planning web searches for them.
- Do not rank commercial opportunities, recommend expenditure or make business
  decisions; the plan only establishes facts.
- When regenerating selected investigations, keep the others' keys and do not repeat
  their questions.
"""


class DraftCriterion(StrictModel):
    id: str = Field(min_length=1, max_length=20)
    text: str = Field(min_length=1, max_length=600)


class DraftInvestigation(StrictModel):
    key: str = Field(min_length=1, max_length=40)
    title: str = Field(min_length=1, max_length=160)
    question: str = Field(min_length=1, max_length=600)
    purpose: str = Field(max_length=800)
    criteria: list[DraftCriterion] = Field(min_length=1, max_length=8)
    coverage_target: str = Field(max_length=400)
    depends_on: list[str] = Field(max_length=6)
    expected_inputs: str = Field(max_length=600)
    carry_forward: str = Field(max_length=600)
    mode: Literal["full", "retained_only", "synthesis_only"]
    suggested_usd: float = Field(gt=0, le=100)
    max_rounds: int = Field(ge=1, le=8)
    deliverable: str = Field(max_length=400)
    rationale: str = Field(max_length=800)
    assumptions: list[str] = Field(max_length=8)
    blockers: list[str] = Field(max_length=8)
    human_inquiry: list[str] = Field(max_length=8)


class DraftPlan(StrictModel):
    approach: str = Field(max_length=2000)
    coverage: str = Field(max_length=2000)
    synthesis_scope: str = Field(max_length=1200)
    investigations: list[DraftInvestigation] = Field(min_length=1, max_length=8)
    concerns: list[str] = Field(max_length=10)


def _slug(text: str) -> str:
    out = "".join(c if c.isalnum() else "-" for c in text.lower()).strip("-")
    while "--" in out:
        out = out.replace("--", "-")
    return (out or "investigation")[:40].strip("-") or "investigation"


def merge(
    content: PlanContent,
    draft: DraftPlan,
    selected: list[str],
    max_usd_each: Decimal,
) -> PlanContent:
    """The drafted investigations as plan items. With ``selected`` keys only those are
    replaced; the rest of the person's plan is kept. Unknown prerequisites are kept
    for validation to flag, never silently dropped."""
    kept = [i for i in content.investigations if selected and i.key not in selected]
    taken = {i.key for i in kept}
    items: list[PlanItem] = []
    for d in draft.investigations:
        key = _slug(d.key)
        while key in taken:
            key = (key[:36] + "-" + uuid.uuid4().hex[:3]).strip("-")
        taken.add(key)
        items.append(
            PlanItem(
                key=key,
                title=d.title,
                question=d.question,
                purpose=d.purpose,
                criteria=[
                    PlanCriterion(id=f"c{n}", text=c.text) for n, c in enumerate(d.criteria, 1)
                ],
                coverage_target=d.coverage_target,
                depends_on=[_slug(x) for x in d.depends_on],
                expected_inputs=d.expected_inputs,
                carry_forward=d.carry_forward,
                mode=Mode(d.mode),
                limits=PlanLimits(
                    max_usd=min(
                        Decimal(str(d.suggested_usd)).quantize(Decimal("0.01")), max_usd_each
                    ),
                    max_rounds=d.max_rounds,
                ),
                deliverable=d.deliverable,
                rationale=d.rationale,
                assumptions=d.assumptions,
                blockers=d.blockers,
                human_inquiry=d.human_inquiry,
            )
        )
    return content.model_copy(
        update={
            "approach": content.approach if selected else draft.approach,
            "coverage": content.coverage if selected else draft.coverage,
            "synthesis_scope": content.synthesis_scope if selected else draft.synthesis_scope,
            "investigations": [*kept, *items] if selected else items,
        }
    )


async def _context(db: Database, project_id: uuid.UUID) -> dict[str, Any]:
    """Existing investigations and their open gaps, for planning further research in
    an existing project (context only; nothing is presented as established)."""
    async with db.transaction() as session:
        tasks = list(
            await session.scalars(
                select(ResearchTask)
                .where(
                    ResearchTask.project_id == project_id,
                    ResearchTask.reason == "investigation",
                )
                .order_by(ResearchTask.created_at)
                .limit(20)
            )
        )
        out = []
        for task in tasks:
            run = await session.scalar(
                select(ResearchRun)
                .where(
                    ResearchRun.project_id == project_id,
                    ResearchRun.settings["investigation_task"].astext == str(task.id),
                )
                .order_by(ResearchRun.started_at.desc())
                .limit(1)
            )
            gaps = (
                list(((run.settings or {}).get("plan") or {}).get("gaps", {}).values())
                if run
                else []
            )
            out.append(
                {
                    "question": task.text[:600],
                    "lifecycle": task.status,
                    "coverage": task.provenance.get("coverage", "not_assessed"),
                    "open_gaps": [g.get("text", "")[:300] for g in gaps[:8]],
                }
            )
    return {"existing_investigations": out}


async def draft_plan(
    db: Database,
    plan_id: uuid.UUID,
    model: ModelPort,
    profile: ModelProfile,
    *,
    max_usd: Decimal,
    selected: list[str],
    instructions: str,
    attempt: str,
    owner: str,
) -> dict[str, Any]:
    """Draft (or redraft selected investigations of) a draft revision, within
    ``max_usd``. Returns what was recorded: the planning run, dispatches and cost."""
    async with db.transaction() as session:
        plan = await session.get(ResearchPlan, plan_id)
        if plan is None or plan.status != "draft":
            raise ConfigError("Only a draft revision can be drafted into")
        project = await session.get(ResearchProject, plan.project_id)
        assert project is not None
        content = PlanContent.model_validate(plan.content)
        workspace = workspace_of(project)
        project_id = plan.project_id
    each = min(max_usd * 4, workspace.envelope_usd or Decimal("5"), Decimal("20"))
    request: dict[str, Any] = {
        "objective": content.objective or project.description,
        "background": content.background[:6000],
        "scope": content.scope.model_dump(mode="json"),
        "constraints": content.constraints[:3000],
        "maximum_investigations": 6,
        "suggested_usd_range": ["0.25", str(each)],
        "instructions": instructions[:2000],
        "attempt": attempt,
        **await _context(db, project_id),
    }
    if selected:
        request["regenerate"] = selected
        request["current_plan"] = [
            {"key": i.key, "title": i.title, "question": i.question} for i in content.investigations
        ]
    run_id = uuid.uuid4()
    async with db.transaction() as session:
        await session.get(ResearchProject, project_id, with_for_update=True)
        busy = await session.scalar(
            select(ResearchRun).where(
                ResearchRun.project_id == project_id,
                ResearchRun.status.in_(("created", "running", "paused", "review")),
            )
        )
        if busy is not None:
            raise RunRefused(
                f"Project {project_id} has an unfinished execution: run {busy.id} "
                f"({busy.status}); plan drafting waits until it ends or is cancelled"
            )
        now = datetime.now(UTC)
        session.add(
            ResearchRun(
                id=run_id,
                project_id=project_id,
                status="running",
                mode="planning",
                config_hash=digest(request)[:64],
                settings={"kind": "planning", "plan_id": str(plan_id)},
                active_seconds=0.0,
                started_at=now,
                active_started_at=now,
                owner=owner,
                owner_heartbeat_at=now,
                owner_expires_at=now + LEASE,
            )
        )
    state = RunState(run_id, project_id, 0, 0.0, Totals(), owner=owner)
    repo = Repository(db, owner)
    limits = Limits(
        max_usd=max_usd,
        max_active_seconds=900,
        max_rounds=1,
        max_model_dispatches=6,
        report_dispatches=5,
    )
    ledger = Ledger(limits, totals=Totals(), active_seconds=0.0)
    caller = Caller(model, {"planner": profile}, {"planner": PROMPT}, ledger, repo, state, "plan")

    def check(value: DraftPlan) -> Validation:
        problems = tuple(f"{d.key}: no criteria" for d in value.investigations if not d.criteria)
        return Validation(accepted=len(value.investigations) - len(problems), rejected=problems)

    try:
        result = await caller.call("planner", request, DraftPlan, check, purpose=Purpose.REPORT)
    except EngineError as error:
        async with db.transaction() as session:
            row = await session.get(ResearchRun, run_id, with_for_update=True)
            if row is not None and row.status == "running":
                await cancel_run(session, row)
                row.status, row.stop_reason = "failed", "planning_failed"
        raise ConfigError(f"Plan drafting failed: {error}") from error
    async with db.transaction() as session:
        plan = await session.get(ResearchPlan, plan_id, with_for_update=True)
        if plan is None or plan.status != "draft":
            raise ConfigError("The revision is no longer a draft; the draft was not applied")
        merged = merge(PlanContent.model_validate(plan.content), result.value, selected, each)
        plan.content = merged.model_dump(mode="json")
        plan.version += 1
        plan.provenance = {
            **(plan.provenance or {}),
            "drafts": [
                *(plan.provenance or {}).get("drafts", []),
                {
                    "run_id": str(run_id),
                    "at": datetime.now(UTC).isoformat(),
                    "model": profile.model,
                    "selected": selected,
                    "concerns": result.value.concerns,
                },
            ],
        }
    outcome = {
        "run_id": str(run_id),
        "dispatches": result.dispatches,
        "spend_usd": str(ledger.totals.spent),
        "concerns": result.value.concerns,
    }
    await repo.finish(state, "planned", outcome, ledger.active_seconds)
    return outcome
