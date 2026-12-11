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

An investigation inside a strategic run (``Scope``) creates no run row: the
project may have only one active run, and that is the strategic one. Its
dispatches and usage carry the strategic run and task ids plus an investigation
id, and its own state (round, carried queries, outcome) is kept on the task under
``investigation``. Each task attempt is one investigation.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from research_engine.db.models import (
    AgentExecution,
    AuditEvent,
    ResearchRun,
    ResearchTask,
    UsageRecord,
)
from research_engine.db.session import Database
from research_engine.pipeline.brief import Brief
from research_engine.pipeline.errors import ConfigError
from research_engine.pipeline.ledger import Bound, Kind, Totals

UNFINISHED = ("created", "running", "paused", "review")
INVESTIGATION = "investigation"


@dataclass(frozen=True)
class Scope:
    """Run as one attempt of a strategic task, inside the strategic run."""

    run_id: uuid.UUID
    task_id: uuid.UUID
    attempt: int


@dataclass(frozen=True)
class RunState:
    run_id: uuid.UUID
    project_id: uuid.UUID
    round: int
    active_seconds: float
    totals: Totals
    # The run's start date: what "current" and "historical" are judged against.
    reference_date: date | None = None
    # Saved when research ends, before the writer runs: {stop, rounds, review_reason}.
    research: dict[str, Any] | None = None
    # Set only for a finished run: the stored outcome, returned without dispatch.
    outcome: dict[str, Any] | None = None
    # Set only for an investigation inside a strategic run (``Scope``).
    task_id: uuid.UUID | None = None
    investigation: str | None = None
    # A programme run resumed while waiting for its child: the saved T1 record.
    current_child: dict[str, Any] | None = None
    # A child investigation's run: the programme run it belongs to.
    programme_run: str | None = None

    @property
    def tags(self) -> dict[str, str]:
        """Provenance tags for the rows this run creates."""
        if self.investigation:
            return {"run_id": str(self.run_id), INVESTIGATION: self.investigation}
        return {"run_id": str(self.run_id)}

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
    rejected: tuple[str, ...] = ()  # items of the reply the stage's validator refused, why


def owned(column: Any, run: RunState) -> Any:
    """Rows of this run in a JSON provenance column: by investigation inside a
    strategic run, otherwise by run id."""
    if run.investigation:
        return column[INVESTIGATION].astext == run.investigation
    return column["run_id"].astext == str(run.run_id)


def _dispatch_rows(run: RunState) -> list[Any]:
    rows = [AgentExecution.project_id == run.project_id, AgentExecution.run_id == run.run_id]
    if run.investigation:
        rows.append(AgentExecution.output[INVESTIGATION].astext == run.investigation)
    return rows


def _usage_rows(run: RunState) -> list[Any]:
    rows = [UsageRecord.project_id == run.project_id, UsageRecord.run_id == run.run_id]
    if run.investigation:
        rows.append(UsageRecord.details[INVESTIGATION].astext == run.investigation)
    return rows


def dispatch_key(kind: Kind) -> str:
    return f"{kind.value}:{uuid.uuid4().hex}"


class Repository:
    def __init__(self, db: Database) -> None:
        self.db = db

    # ------------------------------------------------------------------ runs

    async def open(
        self, brief: Brief, run_id: uuid.UUID | None = None, *, scope: Scope | None = None
    ) -> RunState:
        """Start a new run or resume one with the same brief fingerprint.

        A new run supersedes any unfinished run of the project (only one may be
        active). Resuming settles interrupted dispatches before anything else.
        With a ``scope``, open the task attempt's investigation instead.
        """
        if scope is not None:
            return await self._open_scoped(brief, scope)
        run_id = run_id or uuid.uuid4()
        async with self.db.transaction() as session:
            run = await session.get(ResearchRun, run_id, with_for_update=True)
            waiting = await self._waiting(session, brief.project_id)
            if run is None:
                if brief.parent is not None:
                    await self._check_parent(session, brief)
                child_of = self._authorised_child(waiting, run_id, brief)
                await self._supersede_unfinished(session, brief.project_id)
                run = self._new_run(brief, run_id)
                if child_of is not None:
                    run.settings = {
                        **run.settings,
                        "programme_run": str(child_of.id),
                        "investigation_task": child_of.settings["current_child"]["task"],
                    }
                session.add(run)
                await session.flush()
                if brief.programme is not None:
                    from research_engine.pipeline.investigations import open_programme

                    await open_programme(session, brief, run)
            elif run.project_id != brief.project_id:
                raise ConfigError(f"Run {run_id} belongs to another project")
            elif run.config_hash != brief.fingerprint():
                raise ConfigError(f"Run {run_id} was started with a different brief or mode")
            elif run.status == "waiting":
                # A programme waiting for its child: nothing of its own was in flight.
                await charge_interrupted(session, self._state(run))
            elif run.status not in UNFINISHED and "outcome" not in run.settings:
                raise ConfigError(f"Run {run_id} ended without an outcome ({run.stop_reason})")
            elif run.status in UNFINISHED:
                if waiting is not None and run.settings.get("programme_run") != str(waiting.id):
                    raise ConfigError(self._waiting_message(waiting))
                await self._supersede_unfinished(session, brief.project_id, keep=run_id)
                await charge_interrupted(session, self._state(run))
                run.status, run.active_started_at = "running", datetime.now(UTC)
            return RunState(
                run_id=run.id,
                project_id=run.project_id,
                round=run.wave,
                active_seconds=run.active_seconds or 0.0,
                totals=await self._totals(session, self._state(run)),
                research=run.settings.get("research"),
                outcome=(
                    None
                    if run.status in UNFINISHED or run.status == "waiting"
                    else run.settings.get("outcome")
                ),
                reference_date=(run.started_at or datetime.now(UTC)).date(),
                current_child=run.settings.get("current_child")
                if run.status == "waiting"
                else None,
                programme_run=run.settings.get("programme_run"),
            )

    @staticmethod
    async def _waiting(session: AsyncSession, project_id: uuid.UUID) -> ResearchRun | None:
        row: ResearchRun | None = await session.scalar(
            select(ResearchRun).where(
                ResearchRun.project_id == project_id, ResearchRun.status == "waiting"
            )
        )
        return row

    @staticmethod
    def _waiting_message(waiting: ResearchRun) -> str:
        return (
            f"Programme run {waiting.id} is waiting for its child investigation; "
            "resume or cancel it first"
        )

    def _authorised_child(
        self, waiting: ResearchRun | None, run_id: uuid.UUID, brief: Brief
    ) -> ResearchRun | None:
        """While a programme waits, only its current child (same run id and brief
        fingerprint) may start; nothing supersedes a waiting programme silently."""
        if waiting is None:
            return None
        current = waiting.settings.get("current_child") or {}
        if current.get("run_id") != str(run_id) or current.get("fingerprint") != (
            brief.fingerprint()
        ):
            raise ConfigError(self._waiting_message(waiting))
        return waiting

    @staticmethod
    def _state(run: ResearchRun) -> RunState:
        return RunState(run.id, run.project_id, run.wave, run.active_seconds or 0.0, Totals())

    async def _open_scoped(self, brief: Brief, scope: Scope) -> RunState:
        async with self.db.transaction() as session:
            run = await session.get(ResearchRun, scope.run_id)
            task = await session.get(ResearchTask, scope.task_id, with_for_update=True)
            if (
                run is None
                or task is None
                or {run.project_id, task.project_id} != {brief.project_id}
            ):
                raise ConfigError("The strategic run and task must belong to the brief's project")
            saved = task.provenance.get(INVESTIGATION)
            if saved is None or saved["attempt"] != scope.attempt:
                saved = {
                    "id": uuid.uuid4().hex,
                    "attempt": scope.attempt,
                    "fingerprint": brief.fingerprint(),
                    "round": 0,
                    "active_seconds": 0.0,
                    "started_at": datetime.now(UTC).isoformat(),
                }
                task.provenance = {**task.provenance, INVESTIGATION: saved}
            elif saved["fingerprint"] != brief.fingerprint():
                raise ConfigError(f"Task {task.id} attempt {scope.attempt} had a different brief")
            state = RunState(
                run_id=run.id,
                project_id=run.project_id,
                round=saved["round"],
                active_seconds=saved["active_seconds"],
                totals=Totals(),
                reference_date=datetime.fromisoformat(saved["started_at"]).date(),
                research=saved.get("research"),
                outcome=saved.get("outcome"),
                task_id=task.id,
                investigation=saved["id"],
            )
            if state.outcome is None:
                await charge_interrupted(session, state)
            return replace(state, totals=await self._totals(session, state))

    async def _save(self, session: AsyncSession, run: RunState, values: dict[str, Any]) -> None:
        """Merge values into a scoped investigation's record on its task."""
        task = await session.get(ResearchTask, run.task_id, with_for_update=True)
        record = (task.provenance if task else {}).get(INVESTIGATION) or {}
        if task is None or record.get("id") != run.investigation:
            raise ConfigError(f"Investigation {run.investigation} is no longer on its task")
        task.provenance = {**task.provenance, INVESTIGATION: {**record, **values}}

    async def saved_plan(self, run: RunState) -> dict[str, Any] | None:
        """The plan saved with this run's last completed round."""
        async with self.db.transaction() as session:
            if run.investigation:
                task = await session.get(ResearchTask, run.task_id)
                record = (task.provenance if task else {}).get(INVESTIGATION) or {}
                return record.get("plan")
            row = await session.get(ResearchRun, run.run_id)
            return (row.settings or {}).get("plan") if row else None

    async def previous_plan(self, run: RunState) -> dict[str, Any]:
        """The research plan of the project's latest earlier run, continued by a new
        run (an earlier run without one gives its unsent ``carried_queries``). A
        child investigation's run continues its own investigation's previous run;
        a strategic task's investigation starts afresh."""
        if run.investigation:
            return {}
        async with self.db.transaction() as session:
            this = await session.get(ResearchRun, run.run_id)
            settings = (this.settings if this else None) or {}
            query = (
                select(ResearchRun)
                .where(ResearchRun.project_id == run.project_id, ResearchRun.id != run.run_id)
                .order_by(ResearchRun.started_at.desc())
                .limit(1)
            )
            if settings.get("investigation_task"):
                query = query.where(
                    ResearchRun.settings["investigation_task"].astext
                    == settings["investigation_task"]
                )
            row = await session.scalar(query)
            saved = (row.settings or {}) if row else {}
            if saved.get("plan") is not None:
                return dict(saved["plan"])
            return {"queries": list(saved.get("carried_queries") or [])}

    def _new_run(self, brief: Brief, run_id: uuid.UUID) -> ResearchRun:
        from research_engine.pipeline.corpus import criterion_key  # corpus imports this module

        return ResearchRun(
            id=run_id,
            project_id=brief.project_id,
            status="running",
            mode=brief.mode.value,
            config_hash=brief.fingerprint(),
            settings={
                "question": brief.question,
                # Stable criterion identities, so a later follow-up can name these.
                "criteria": {c.criterion_id: criterion_key(c) for c in brief.criteria},
                **({"parent_run": str(brief.parent.run_id)} if brief.parent is not None else {}),
            },
            active_seconds=0.0,
            started_at=datetime.now(UTC),
            active_started_at=datetime.now(UTC),
        )

    @staticmethod
    async def _check_parent(session: AsyncSession, brief: Brief) -> None:
        """A follow-up's parent run must be a finished run of the same project that
        ran with the parent brief named (same fingerprint)."""
        assert brief.parent is not None
        parent = await session.get(ResearchRun, brief.parent.run_id)
        if parent is None or parent.project_id != brief.project_id:
            raise ConfigError(f"Parent run {brief.parent.run_id} is not in this project")
        if parent.config_hash != brief.parent.fingerprint:
            raise ConfigError("The parent brief does not match the parent run's fingerprint")
        if parent.status in UNFINISHED:
            raise ConfigError(f"Parent run {brief.parent.run_id} has not finished")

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
        from research_engine.pipeline.investigations import release

        for run in stale:
            await charge_interrupted(session, self._state(run))
            run.status, run.stop_reason = "cancelled", "superseded"
            await release(session, run, "superseded")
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

    async def totals(self, run: RunState) -> Totals:
        async with self.db.transaction() as session:
            return await self._totals(session, run)

    async def _totals(self, session: AsyncSession, run: RunState) -> Totals:
        """The run's rows; for a programme run also its child runs' rows and active
        seconds (invariant I3: a run has at most one ``programme_run``)."""
        kids: list[tuple[uuid.UUID, float | None]] = []
        if not run.investigation:
            kids = [
                (i, s)
                for i, s in (
                    await session.execute(
                        select(ResearchRun.id, ResearchRun.active_seconds).where(
                            ResearchRun.project_id == run.project_id,
                            ResearchRun.settings["programme_run"].astext == str(run.run_id),
                        )
                    )
                ).all()
            ]
        usage_rows, dispatch_rows = _usage_rows(run), _dispatch_rows(run)
        if kids:
            ids = [run.run_id, *(i for i, _ in kids)]
            usage_rows = [UsageRecord.project_id == run.project_id, UsageRecord.run_id.in_(ids)]
            dispatch_rows = [
                AgentExecution.project_id == run.project_id,
                AgentExecution.run_id.in_(ids),
            ]
        usage = (
            await session.execute(
                select(UsageRecord.cost_kind, func.coalesce(func.sum(UsageRecord.cost), 0))
                .where(*usage_rows)
                .group_by(UsageRecord.cost_kind)
            )
        ).all()
        by_kind = {kind: Decimal(total) for kind, total in usage}
        counts: dict[str, int] = {}
        keys = await session.scalars(select(AgentExecution.operation_key).where(*dispatch_rows))
        for key in keys:
            kind = key.split(":", 1)[0]
            counts[kind] = counts.get(kind, 0) + 1
        return Totals(
            spent=by_kind.get("reported", Decimal(0)),
            charged=by_kind.get("estimated", Decimal(0)),
            model_dispatches=counts.get(Kind.MODEL.value, 0),
            searches=counts.get(Kind.SEARCH.value, 0),
            fetches=counts.get(Kind.FETCH.value, 0),
            child_seconds=sum(s or 0.0 for _, s in kids),
        )

    async def finish(
        self, run: RunState, stop: str, outcome: dict[str, Any], active_seconds: float
    ) -> None:
        async with self.db.transaction() as session:
            if run.investigation:
                values = {"outcome": outcome, "stop": stop, "active_seconds": active_seconds}
                await self._save(session, run, values)
                return
            row = await self._run(session, run)
            row.status, row.stop_reason = "completed", stop
            row.settings = {**row.settings, "outcome": outcome}
            row.active_seconds, row.active_started_at = active_seconds, None
            row.ended_at = datetime.now(UTC)
            from research_engine.pipeline.investigations import close_execution

            await close_execution(
                session,
                row,
                stop=stop,
                coverage=str(outcome.get("coverage", "not_assessed")),
                blocked_reason=outcome.get("blocked_reason"),
            )

    async def save_round(
        self, run: RunState, round_no: int, plan: dict[str, Any], active_seconds: float
    ) -> None:
        async with self.db.transaction() as session:
            if run.investigation:
                values = {"round": round_no, "active_seconds": active_seconds}
                await self._save(session, run, {**values, "plan": plan})
                return
            row = await self._run(session, run)
            row.wave, row.active_seconds = round_no, active_seconds
            row.settings = {**row.settings, "plan": plan}

    async def save_plan(self, run: RunState, plan: dict[str, Any]) -> None:
        """The plan as it stands inside a round (after planning, after discovery), so
        a resumed round neither plans again nor repeats work already done."""
        async with self.db.transaction() as session:
            if run.investigation:
                await self._save(session, run, {"plan": plan})
                return
            row = await self._run(session, run)
            row.settings = {**row.settings, "plan": plan}

    async def save_research(
        self, run: RunState, research: dict[str, Any], active_seconds: float
    ) -> None:
        """Persist how research ended before the writer runs (plan §4.4)."""
        async with self.db.transaction() as session:
            if run.investigation:
                values = {"research": research, "active_seconds": active_seconds}
                await self._save(session, run, values)
                return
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
                    task_id=run.task_id,
                    agent=dispatch.agent,
                    operation_key=dispatch.key,
                    status="started",
                    provider=dispatch.provider,
                    model=dispatch.model,
                    prompt_hash=dispatch.prompt_hash,
                    output={
                        **dispatch.meta,
                        **({INVESTIGATION: run.investigation} if run.investigation else {}),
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
            if receipt.rejected:
                row.output = {**row.output, "rejected": list(receipt.rejected)}
            session.add(
                UsageRecord(
                    project_id=run.project_id,
                    run_id=run.run_id,
                    task_id=run.task_id,
                    operation_key=dispatch.key,
                    provider=dispatch.provider,
                    model=dispatch.model,
                    input_tokens=receipt.input_tokens,
                    output_tokens=receipt.output_tokens,
                    cost=receipt.cost,
                    cost_kind="reported" if receipt.cost_known else "estimated",
                    details={**receipt.details, **run.tags}
                    if run.investigation
                    else receipt.details,
                )
            )
            if run.investigation:
                await self._save(session, run, {"active_seconds": receipt.active_seconds})
                return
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


async def charge_interrupted(session: AsyncSession, run: RunState) -> None:
    """A dispatch started but never settled may have been charged by the provider.

    It is charged at its admission bound, exactly once (the usage row is unique
    per dispatch), and marked interrupted so it is never settled again.
    """
    settled = select(UsageRecord.operation_key).where(UsageRecord.run_id == run.run_id)
    lost = (
        await session.scalars(
            select(AgentExecution).where(
                *_dispatch_rows(run),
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
                run_id=run.run_id,
                task_id=run.task_id,
                operation_key=row.operation_key,
                provider=row.provider or "unknown",
                model=row.model,
                cost=Decimal((row.output or {})["bound_usd"]),
                cost_kind="estimated",
                details={"interrupted": True, **run.tags},
            )
        )
    await session.flush()
