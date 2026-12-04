"""Project-scoped persistence for runs and dispatches (plan §4.1, §5.1, §5.2).

Uses the existing schema unchanged:

- ``runs``: one row per run. ``config_hash`` is the brief fingerprint, ``mode`` the
  execution mode, ``wave`` the last saved round, ``settings`` the brief snapshot,
  carried queries and, once finished, the stored outcome.
- ``agent_executions``: one row per physical dispatch, written ``started`` before
  the call leaves the process. ``output`` holds the call identity and its bound.
- ``usage``: one settlement row per dispatch (``reported`` when usage is known,
  ``estimated`` when charged at the bound). Unique per dispatch, so settling is
  idempotent.

Every query filters by project; a run id from another project is refused.
Corpus, round and assessment storage arrive with the stages in phases 2–3.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from research_engine.db.models import AgentExecution, AuditEvent, ResearchRun, UsageRecord
from research_engine.db.session import Database
from research_engine.pipeline.brief import Brief
from research_engine.pipeline.errors import ConfigError
from research_engine.pipeline.ledger import Bound, Kind, Totals

UNFINISHED = ("created", "running", "paused", "review")


@dataclass(frozen=True)
class RunState:
    run_id: uuid.UUID
    project_id: uuid.UUID
    round: int
    active_seconds: float
    totals: Totals
    carried_queries: tuple[dict[str, Any], ...] = ()
    # The run's start date: what "current" and "historical" are judged against.
    reference_date: date | None = None
    # Saved when research ends, before the writer runs: {stop, rounds, review_reason}.
    research: dict[str, Any] | None = None
    # Set only for a finished run: the stored outcome, returned without dispatch.
    outcome: dict[str, Any] | None = None

    @property
    def finished(self) -> bool:
        return self.outcome is not None


@dataclass(frozen=True)
class Dispatch:
    """One physical call about to be sent."""

    key: str
    kind: Kind
    agent: str
    provider: str
    bound: Bound
    identity: str | None = None
    model: str | None = None
    prompt_hash: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Receipt:
    """What came back. ``cost`` is what the ledger settled; ``cost_known`` says whether
    it came from reported usage or is the bound charged for unknown usage."""

    status: str  # completed | failed
    cost: Decimal
    cost_known: bool
    active_seconds: float
    text: str | None = None
    usable: bool = False
    error: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    details: dict[str, Any] = field(default_factory=dict)


def dispatch_key(kind: Kind) -> str:
    return f"{kind.value}:{uuid.uuid4().hex}"


class Repository:
    def __init__(self, db: Database) -> None:
        self.db = db

    # ------------------------------------------------------------------ runs

    async def open(self, brief: Brief, run_id: uuid.UUID | None = None) -> RunState:
        """Start a new run or resume one with the same brief fingerprint.

        A new run supersedes any unfinished run of the project (only one may be
        active). Resuming settles interrupted dispatches before anything else.
        """
        run_id = run_id or uuid.uuid4()
        async with self.db.transaction() as session:
            run = await session.get(ResearchRun, run_id, with_for_update=True)
            if run is None:
                await self._supersede_unfinished(session, brief.project_id)
                run = self._new_run(brief, run_id)
                session.add(run)
                await session.flush()
            elif run.project_id != brief.project_id:
                raise ConfigError(f"Run {run_id} belongs to another project")
            elif run.config_hash != brief.fingerprint():
                raise ConfigError(f"Run {run_id} was started with a different brief or mode")
            elif run.status not in UNFINISHED and "outcome" not in run.settings:
                raise ConfigError(f"Run {run_id} ended without an outcome ({run.stop_reason})")
            elif run.status in UNFINISHED:
                await self._supersede_unfinished(session, brief.project_id, keep=run_id)
                await self._settle_interrupted(session, run)
                run.status, run.active_started_at = "running", datetime.now(UTC)
            return RunState(
                run_id=run.id,
                project_id=run.project_id,
                round=run.wave,
                active_seconds=run.active_seconds or 0.0,
                totals=await self._totals(session, run),
                carried_queries=tuple(run.settings.get("carried_queries", ())),
                research=run.settings.get("research"),
                outcome=None if run.status in UNFINISHED else run.settings.get("outcome"),
                reference_date=(run.started_at or datetime.now(UTC)).date(),
            )

    def _new_run(self, brief: Brief, run_id: uuid.UUID) -> ResearchRun:
        return ResearchRun(
            id=run_id,
            project_id=brief.project_id,
            status="running",
            mode=brief.mode.value,
            config_hash=brief.fingerprint(),
            settings={"question": brief.question, "carried_queries": []},
            active_seconds=0.0,
            started_at=datetime.now(UTC),
            active_started_at=datetime.now(UTC),
        )

    async def _supersede_unfinished(
        self, session: AsyncSession, project_id: uuid.UUID, keep: uuid.UUID | None = None
    ) -> None:
        stale = (
            await session.scalars(
                select(ResearchRun).where(
                    ResearchRun.project_id == project_id,
                    ResearchRun.status.in_(UNFINISHED),
                    ResearchRun.id != keep,
                )
            )
        ).all()
        for run in stale:
            await self._settle_interrupted(session, run)
            run.status, run.stop_reason = "cancelled", "superseded"
            run.ended_at, run.active_started_at = datetime.now(UTC), None
            session.add(
                AuditEvent(
                    project_id=project_id,
                    run_id=run.id,
                    actor="pipeline",
                    event="run_superseded",
                    details={"by_new_run": True},
                )
            )
        await session.flush()

    async def _settle_interrupted(self, session: AsyncSession, run: ResearchRun) -> None:
        """A dispatch started but never settled may have been charged by the provider.

        It is charged at its admission bound, exactly once (the usage row is unique
        per dispatch), and marked interrupted so it is never settled again.
        """
        settled = select(UsageRecord.operation_key).where(UsageRecord.run_id == run.id)
        lost = (
            await session.scalars(
                select(AgentExecution).where(
                    AgentExecution.project_id == run.project_id,
                    AgentExecution.run_id == run.id,
                    AgentExecution.status == "started",
                    AgentExecution.operation_key.not_in(settled),
                )
            )
        ).all()
        for row in lost:
            row.status, row.error = "interrupted", "No receipt: charged at admission bound"
            session.add(
                UsageRecord(
                    project_id=run.project_id,
                    run_id=run.id,
                    operation_key=row.operation_key,
                    provider=row.provider or "unknown",
                    model=row.model,
                    cost=Decimal((row.output or {})["bound_usd"]),
                    cost_kind="estimated",
                    details={"interrupted": True},
                )
            )
        await session.flush()

    async def _totals(self, session: AsyncSession, run: ResearchRun) -> Totals:
        usage = (
            await session.execute(
                select(UsageRecord.cost_kind, func.coalesce(func.sum(UsageRecord.cost), 0))
                .where(UsageRecord.project_id == run.project_id, UsageRecord.run_id == run.id)
                .group_by(UsageRecord.cost_kind)
            )
        ).all()
        by_kind = {kind: Decimal(total) for kind, total in usage}
        counts: dict[str, int] = {}
        keys = await session.scalars(
            select(AgentExecution.operation_key).where(
                AgentExecution.project_id == run.project_id, AgentExecution.run_id == run.id
            )
        )
        for key in keys:
            kind = key.split(":", 1)[0]
            counts[kind] = counts.get(kind, 0) + 1
        return Totals(
            spent=by_kind.get("reported", Decimal(0)),
            charged=by_kind.get("estimated", Decimal(0)),
            model_dispatches=counts.get(Kind.MODEL.value, 0),
            searches=counts.get(Kind.SEARCH.value, 0),
            fetches=counts.get(Kind.FETCH.value, 0),
        )

    async def finish(
        self, run: RunState, stop: str, outcome: dict[str, Any], active_seconds: float
    ) -> None:
        async with self.db.transaction() as session:
            row = await self._run(session, run)
            row.status, row.stop_reason = "completed", stop
            row.settings = {**row.settings, "outcome": outcome}
            row.active_seconds, row.active_started_at = active_seconds, None
            row.ended_at = datetime.now(UTC)

    async def save_round(
        self, run: RunState, round_no: int, carried: list[dict[str, Any]], active_seconds: float
    ) -> None:
        async with self.db.transaction() as session:
            row = await self._run(session, run)
            row.wave, row.active_seconds = round_no, active_seconds
            row.settings = {**row.settings, "carried_queries": carried}

    async def save_research(
        self, run: RunState, research: dict[str, Any], active_seconds: float
    ) -> None:
        """Persist how research ended before the writer runs (plan §4.4)."""
        async with self.db.transaction() as session:
            row = await self._run(session, run)
            row.stop_reason, row.active_seconds = research["stop"], active_seconds
            row.settings = {**row.settings, "research": research}

    async def _run(self, session: AsyncSession, run: RunState) -> ResearchRun:
        row = await session.get(ResearchRun, run.run_id, with_for_update=True)
        if row is None or row.project_id != run.project_id:
            raise ConfigError(f"Run {run.run_id} not found in project {run.project_id}")
        return row

    # ------------------------------------------------------------------ dispatches

    async def begin(self, run: RunState, dispatch: Dispatch) -> None:
        """Persist the dispatch before it leaves the process."""
        async with self.db.transaction() as session:
            session.add(
                AgentExecution(
                    project_id=run.project_id,
                    run_id=run.run_id,
                    agent=dispatch.agent,
                    operation_key=dispatch.key,
                    status="started",
                    provider=dispatch.provider,
                    model=dispatch.model,
                    prompt_hash=dispatch.prompt_hash,
                    output={
                        **dispatch.meta,
                        "identity": dispatch.identity,
                        "bound_usd": str(dispatch.bound.usd),
                    },
                )
            )

    async def settle(self, run: RunState, dispatch: Dispatch, receipt: Receipt) -> None:
        """Record the receipt, its settlement and the run's active time together."""
        async with self.db.transaction() as session:
            row = (
                await session.scalars(
                    select(AgentExecution).where(
                        AgentExecution.project_id == run.project_id,
                        AgentExecution.run_id == run.run_id,
                        AgentExecution.operation_key == dispatch.key,
                    )
                )
            ).one()
            row.status, row.error = receipt.status, receipt.error
            row.output = {**(row.output or {}), "text": receipt.text, "usable": receipt.usable}
            session.add(
                UsageRecord(
                    project_id=run.project_id,
                    run_id=run.run_id,
                    operation_key=dispatch.key,
                    provider=dispatch.provider,
                    model=dispatch.model,
                    input_tokens=receipt.input_tokens,
                    output_tokens=receipt.output_tokens,
                    cost=receipt.cost,
                    cost_kind="reported" if receipt.cost_known else "estimated",
                    details=receipt.details,
                )
            )
            await session.execute(
                update(ResearchRun)
                .where(ResearchRun.id == run.run_id, ResearchRun.project_id == run.project_id)
                .values(active_seconds=receipt.active_seconds)
            )

    async def reusable(self, project_id: uuid.UUID, identity: str) -> str | None:
        """The stored text of a usable completed call with this identity, in any run
        of the project."""
        async with self.db.transaction() as session:
            return await session.scalar(
                select(AgentExecution.output["text"].astext)
                .where(
                    AgentExecution.project_id == project_id,
                    AgentExecution.status == "completed",
                    AgentExecution.output["identity"].astext == identity,
                    AgentExecution.output["usable"].as_boolean().is_(True),
                )
                .order_by(AgentExecution.created_at.desc())
                .limit(1)
            )
