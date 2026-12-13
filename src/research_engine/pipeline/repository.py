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

Execution ownership: one driver executes a run. A new run is refused while the
project has an unfinished one (``RunRefused``); nothing is superseded. Opening a run
(new or resumed) takes the project row lock first, the same order as ``run cancel``,
so concurrent starts and resumes are decided one at a time. The driver holds a lease
(``runs.owner``, ``owner_expires_at``, database time) that its heartbeat renews; a
resume is refused while another driver's lease is live (``ExecutionOwned``). After
expiry a resume takes the run over, charging the previous driver's unsettled
dispatches at their bounds first (``charge_interrupted``), so nothing ambiguous is
sent again. Every dispatch, save and settlement checks that its driver still holds a
live lease (``OwnershipLost``). A programme run and its child run share one owner:
the child opens and resumes only under its waiting programme's live owner.
"""

from __future__ import annotations

import os
import socket
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from research_engine.db.models import (
    AgentExecution,
    ResearchProject,
    ResearchRun,
    UsageRecord,
)
from research_engine.db.session import Database
from research_engine.pipeline.brief import Brief
from research_engine.pipeline.errors import (
    ConfigError,
    ExecutionOwned,
    OwnershipLost,
    RunCancelled,
    RunRefused,
)
from research_engine.pipeline.ledger import Bound, Kind, Totals

UNFINISHED = ("created", "running", "paused", "review")
LEASE = timedelta(seconds=300)  # how long a driver's ownership lasts without a heartbeat
HEARTBEAT_SECONDS = 60  # how often a live driver renews it
ACTIVE_RUN_INDEX = "uq_active_project_run"


def new_owner() -> str:
    """An identity for one driver process: host, process and a random part."""
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"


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
    # A programme run resumed while waiting for its child: the saved T1 record.
    current_child: dict[str, Any] | None = None
    # A child investigation's run: the programme run it belongs to.
    programme_run: str | None = None
    # The driver that opened the run and holds its lease (None for a finished run).
    owner: str | None = None

    @property
    def tags(self) -> dict[str, str]:
        """Provenance tags for the rows this run creates."""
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
    """Rows of this run in a JSON provenance column."""
    return column["run_id"].astext == str(run.run_id)


def _dispatch_rows(run: RunState) -> list[Any]:
    return [AgentExecution.project_id == run.project_id, AgentExecution.run_id == run.run_id]


def _usage_rows(run: RunState) -> list[Any]:
    return [UsageRecord.project_id == run.project_id, UsageRecord.run_id == run.run_id]


def dispatch_key(kind: Kind) -> str:
    return f"{kind.value}:{uuid.uuid4().hex}"


class Repository:
    def __init__(self, db: Database, owner: str | None = None) -> None:
        self.db = db
        self.owner = owner or new_owner()

    # ------------------------------------------------------------------ runs

    async def open(self, brief: Brief, run_id: uuid.UUID | None = None) -> RunState:
        """Start a new run or resume one with the same brief fingerprint, as this
        repository's owner (see the module notes).

        A new run is refused while the project has an unfinished run (``RunRefused``);
        only a waiting programme's authorised child may start then. Resuming takes
        ownership (``ExecutionOwned`` while another driver's lease is live) and settles
        interrupted dispatches before anything else.
        """
        run_id = run_id or uuid.uuid4()
        try:
            async with self.db.transaction() as session:
                return await self._open(session, brief, run_id)
        except IntegrityError as error:
            if ACTIVE_RUN_INDEX not in str(error.orig):
                raise
            async with self.db.transaction() as session:
                row = await self._unfinished(session, brief.project_id)
            raise RunRefused(
                self._unfinished_message(row)
                if row is not None
                else f"Project {brief.project_id} has an unfinished execution"
            ) from None

    async def _open(self, session: AsyncSession, brief: Brief, run_id: uuid.UUID) -> RunState:
        project = await session.scalar(
            select(ResearchProject.id)
            .where(ResearchProject.id == brief.project_id)
            .with_for_update(key_share=True)  # FOR NO KEY UPDATE
        )
        if project is None:
            raise ConfigError(f"Project {brief.project_id} does not exist")
        now = await _now(session)
        # A waiting programme before the run itself, as ``cancel`` locks them.
        waiting = await self._waiting(session, brief.project_id)
        run = await session.get(ResearchRun, run_id, with_for_update=True)
        if run is None:
            if brief.parent is not None:
                await self._check_parent(session, brief)
            if waiting is None:
                await self._check_not_cancelled_child(session, brief.project_id, run_id)
            child_of = self._authorised_child(waiting, run_id, brief)
            if child_of is None:
                row = await self._unfinished(session, brief.project_id)
                if row is not None:
                    raise RunRefused(self._unfinished_message(row))
            else:
                self._check_programme_owner(child_of, now)
            run = self._new_run(brief, run_id)
            self._acquire(run, now)
            if child_of is not None:
                run.settings = {
                    **run.settings,
                    "programme_run": str(child_of.id),
                    "investigation_task": child_of.settings["current_child"]["task"],
                }
            session.add(run)
            await session.flush()
            from research_engine.pipeline.investigations import open_programme, open_standalone

            if brief.programme is not None:
                await open_programme(session, brief, run)
            elif child_of is None:
                await open_standalone(session, brief, run)
        elif run.project_id != brief.project_id:
            raise ConfigError(f"Run {run_id} belongs to another project")
        elif run.config_hash != brief.fingerprint():
            raise ConfigError(f"Run {run_id} was started with a different brief or mode")
        elif run.status == "waiting":
            # A programme waiting for its child: nothing of its own was in flight.
            self._acquire(run, now)
            await charge_interrupted(session, self._state(run))
        elif run.status not in UNFINISHED and "outcome" not in run.settings:
            raise ConfigError(f"Run {run_id} ended without an outcome ({run.stop_reason})")
        elif run.status in UNFINISHED:
            if waiting is not None and run.settings.get("programme_run") != str(waiting.id):
                raise RunRefused(self._waiting_message(waiting))
            if waiting is not None:
                self._check_programme_owner(waiting, now)
            # A child's owner is always its programme's owner: holding the programme
            # (taken over after its lease expired) takes the child over with it.
            self._acquire(run, now, inherited=waiting is not None)
            await charge_interrupted(session, self._state(run))
            run.status, run.active_started_at = "running", datetime.now(UTC)
        active = run.status in UNFINISHED or run.status == "waiting"
        return RunState(
            run_id=run.id,
            project_id=run.project_id,
            round=run.wave,
            active_seconds=run.active_seconds or 0.0,
            totals=await self._totals(session, self._state(run)),
            research=run.settings.get("research"),
            outcome=None if active else run.settings.get("outcome"),
            reference_date=(run.started_at or datetime.now(UTC)).date(),
            current_child=run.settings.get("current_child") if run.status == "waiting" else None,
            programme_run=run.settings.get("programme_run"),
            owner=self.owner if active else None,
        )

    def _acquire(self, run: ResearchRun, now: datetime, *, inherited: bool = False) -> None:
        """Take (or renew) the run's ownership; refused while another driver's lease
        is live, unless ownership comes with the programme this driver holds."""
        if run.owner not in (None, self.owner) and _live(run, now) and not inherited:
            raise ExecutionOwned(
                f"Run {run.id} is being executed by {run.owner} (lease until "
                f"{run.owner_expires_at:%Y-%m-%d %H:%M:%S %Z}); wait for it to finish or "
                f"for the lease to expire, or cancel it with `run cancel {run.id}`"
            )
        run.owner, run.owner_heartbeat_at, run.owner_expires_at = self.owner, now, now + LEASE

    def _check_programme_owner(self, programme: ResearchRun, now: datetime) -> None:
        """A child runs only inside its programme's execution: under the waiting
        programme's own live owner."""
        if programme.owner != self.owner or not _live(programme, now):
            raise ExecutionOwned(
                f"Programme run {programme.id} is not executed by this driver; resume the "
                "programme run to continue its child"
            )

    @staticmethod
    async def _unfinished(session: AsyncSession, project_id: uuid.UUID) -> ResearchRun | None:
        row: ResearchRun | None = await session.scalar(
            select(ResearchRun)
            .where(ResearchRun.project_id == project_id, ResearchRun.status.in_(UNFINISHED))
            .limit(1)
        )
        return row

    @staticmethod
    def _unfinished_message(row: ResearchRun) -> str:
        return (
            f"Project {row.project_id} has an unfinished execution: run {row.id} "
            f"({row.status}). Resume it with --run-id {row.id}, or cancel it with "
            f"`run cancel {row.id}`, before starting another"
        )

    async def renew(self) -> int:
        """Heartbeat: extend this owner's live leases (a programme run and its child
        together). An expired lease is not revived. Returns the runs renewed."""
        async with self.db.transaction() as session:
            result = await session.execute(
                update(ResearchRun)
                .where(ResearchRun.owner == self.owner, ResearchRun.owner_expires_at > func.now())
                .values(owner_heartbeat_at=func.now(), owner_expires_at=func.now() + LEASE)
            )
            return int(getattr(result, "rowcount", 0) or 0)

    async def release(self) -> None:
        """This driver stops: its runs keep their state (to be resumed) but no owner."""
        async with self.db.transaction() as session:
            await session.execute(
                update(ResearchRun)
                .where(ResearchRun.owner == self.owner)
                .values(owner=None, owner_heartbeat_at=None, owner_expires_at=None)
            )

    @staticmethod
    async def _waiting(session: AsyncSession, project_id: uuid.UUID) -> ResearchRun | None:
        row: ResearchRun | None = await session.scalar(
            select(ResearchRun)
            .where(ResearchRun.project_id == project_id, ResearchRun.status == "waiting")
            .with_for_update()
        )
        return row

    @staticmethod
    async def _check_not_cancelled_child(
        session: AsyncSession, project_id: uuid.UUID, run_id: uuid.UUID
    ) -> None:
        """A child admitted by a programme that was cancelled before the child opened
        never opens (as an ordinary run or otherwise)."""
        owner = await session.scalar(
            select(ResearchRun)
            .where(
                ResearchRun.project_id == project_id,
                ResearchRun.settings["current_child"]["run_id"].astext == str(run_id),
            )
            .with_for_update()
        )
        if owner is not None and owner.status == "cancelled":
            raise RunCancelled(
                f"Programme run {owner.id} was cancelled before child {run_id} opened"
            )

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
            raise RunRefused(self._waiting_message(waiting))
        return waiting

    @staticmethod
    def _state(run: ResearchRun) -> RunState:
        return RunState(run.id, run.project_id, run.wave, run.active_seconds or 0.0, Totals())

    async def saved_plan(self, run: RunState) -> dict[str, Any] | None:
        """The plan saved with this run's last completed round."""
        async with self.db.transaction() as session:
            row = await session.get(ResearchRun, run.run_id)
            return (row.settings or {}).get("plan") if row else None

    async def previous_plan(self, run: RunState) -> dict[str, Any]:
        """The research plan of this investigation's latest earlier run, continued by a
        new run (an earlier run without one gives its unsent ``carried_queries``).

        Runs of other investigations never contribute, whatever their criterion ids.
        A historical run that predates investigation identities belongs to this one
        only when its question and criterion keys are exactly this run's (and it is
        neither a programme nor a child run)."""
        async with self.db.transaction() as session:
            this = await session.get(ResearchRun, run.run_id)
            settings = (this.settings if this else None) or {}
            task = settings.get("investigation_task")
            criteria = sorted((settings.get("criteria") or {}).values())
            earlier = [ResearchRun.project_id == run.project_id, ResearchRun.id != run.run_id]
            if this is not None:
                earlier.append(ResearchRun.started_at <= this.started_at)
            historical = (
                select(ResearchRun)
                .where(
                    *earlier,
                    ~ResearchRun.settings.has_key("investigation_task"),
                    ~ResearchRun.settings.has_key("programme_run"),
                    ResearchRun.settings["question"].astext == settings.get("question"),
                )
                .order_by(ResearchRun.started_at.desc())
            )
            candidates = [
                r
                for r in (await session.scalars(historical)).all()
                if sorted((r.settings.get("criteria") or {}).values()) == criteria
            ][:1]
            if task:
                own = await session.scalar(
                    select(ResearchRun)
                    .where(*earlier, ResearchRun.settings["investigation_task"].astext == task)
                    .order_by(ResearchRun.started_at.desc())
                    .limit(1)
                )
                candidates += [own] if own is not None else []
            if not candidates:
                return {"queries": []}
            row = max(candidates, key=lambda r: r.started_at)
            saved = row.settings or {}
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

    async def totals(self, run: RunState) -> Totals:
        async with self.db.transaction() as session:
            return await self._totals(session, run)

    async def _totals(self, session: AsyncSession, run: RunState) -> Totals:
        """The run's rows; for a programme run also its child runs' rows and active
        seconds (invariant I3: a run has at most one ``programme_run``)."""
        kids: list[tuple[uuid.UUID, float | None]] = [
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
            row = await self.lock(session, run)
            row.status, row.stop_reason = "completed", stop
            row.settings = {**row.settings, "outcome": outcome}
            row.active_seconds, row.active_started_at = active_seconds, None
            row.ended_at = datetime.now(UTC)
            row.owner, row.owner_heartbeat_at, row.owner_expires_at = None, None, None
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
            row = await self.lock(session, run)
            row.wave, row.active_seconds = round_no, active_seconds
            row.settings = {**row.settings, "plan": plan}

    async def save_plan(self, run: RunState, plan: dict[str, Any]) -> None:
        """The plan as it stands inside a round (after planning, after discovery), so
        a resumed round neither plans again nor repeats work already done."""
        async with self.db.transaction() as session:
            row = await self.lock(session, run)
            row.settings = {**row.settings, "plan": plan}

    async def save_research(
        self, run: RunState, research: dict[str, Any], active_seconds: float
    ) -> None:
        """Persist how research ended before the writer runs (plan §4.4)."""
        async with self.db.transaction() as session:
            row = await self.lock(session, run)
            row.stop_reason, row.active_seconds = research["stop"], active_seconds
            row.settings = {**row.settings, "research": research}

    async def lock(self, session: AsyncSession, run: RunState) -> ResearchRun:
        """The run's row, locked for this transaction; ``RunCancelled`` once it was
        cancelled, ``OwnershipLost`` unless this driver still holds a live lease.
        Lock order: a programme run, then its child run, then tasks."""
        row = await session.get(
            ResearchRun, run.run_id, with_for_update=True, populate_existing=True
        )
        if row is None or row.project_id != run.project_id:
            raise ConfigError(f"Run {run.run_id} not found in project {run.project_id}")
        if row.status == "cancelled":
            raise RunCancelled(f"Run {run.run_id} was cancelled ({row.stop_reason})")
        _fence(run, row.owner, _live(row, await _now(session)))
        return row

    # ------------------------------------------------------------------ dispatches

    async def begin(self, run: RunState, dispatch: Dispatch) -> None:
        """Persist the dispatch before it leaves the process. A cancelled run sends
        nothing more: the share lock orders this against ``cancel``, which therefore
        either sees this dispatch (and charges it) or is seen here."""
        async with self.db.transaction() as session:
            found = (
                await session.execute(
                    select(
                        ResearchRun.status,
                        ResearchRun.owner,
                        ResearchRun.owner_expires_at > func.now(),
                    )
                    .where(ResearchRun.id == run.run_id, ResearchRun.project_id == run.project_id)
                    .with_for_update(read=True)
                )
            ).one_or_none()
            if found is None:
                raise ConfigError(f"Run {run.run_id} not found in project {run.project_id}")
            status, owner, live = found
            if status == "cancelled":
                raise RunCancelled(f"Run {run.run_id} was cancelled")
            _fence(run, owner, bool(live))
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
        """Record the receipt, its settlement and the run's active time together.
        A dispatch already charged at its bound (the run was cancelled or superseded
        meanwhile) keeps that charge: the late receipt is kept, never charged again."""
        async with self.db.transaction() as session:
            # Run row first, then the dispatch: the same lock order as ``cancel``.
            current = await session.get(
                ResearchRun, run.run_id, with_for_update=True, populate_existing=True
            )
            row = (
                await session.scalars(
                    select(AgentExecution).where(
                        AgentExecution.project_id == run.project_id,
                        AgentExecution.run_id == run.run_id,
                        AgentExecution.operation_key == dispatch.key,
                    )
                )
            ).one()
            if row.status == "interrupted":
                row.output = {**(row.output or {}), "late_receipt": receipt.status}
                return
            row.status, row.error = receipt.status, receipt.error
            row.output = {**(row.output or {}), "text": receipt.text, "usable": receipt.usable}
            if receipt.rejected:
                row.output = {**row.output, "rejected": list(receipt.rejected)}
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
            if current is not None and current.owner == run.owner:
                # The receipt is the truth whoever holds the run now; the run's own
                # state is written only by its owner.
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


async def _now(session: AsyncSession) -> datetime:
    """Database time: every lease is judged by one clock."""
    now: datetime = (await session.execute(select(func.now()))).scalar_one()
    return now


def _live(row: ResearchRun, now: datetime) -> bool:
    return row.owner_expires_at is not None and row.owner_expires_at > now


def _fence(run: RunState, owner: str | None, live: bool) -> None:
    """The driver of ``run`` may act only while it holds the run's live lease. (A run
    state without an owner, and a run row without one, predate ownership.)"""
    if owner is None and run.owner is None:
        return
    if owner != run.owner or not live:
        raise OwnershipLost(
            f"Run {run.run_id} is no longer owned by this driver "
            + ("(its lease expired)" if owner == run.owner else f"(now {owner or 'released'})")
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
                operation_key=row.operation_key,
                provider=row.provider or "unknown",
                model=row.model,
                cost=Decimal((row.output or {})["bound_usd"]),
                cost_kind="estimated",
                details={"interrupted": True, **run.tags},
            )
        )
    await session.flush()
