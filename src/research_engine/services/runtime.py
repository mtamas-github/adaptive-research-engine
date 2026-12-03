"""Persistent run-wide active processing time, independent of approval waiting.

One clock runs under the driver's advisory lock. Monotonic time measures live
processing; five-second checkpoints survive restarts without billing offline time.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, text

from research_engine.db.models import AgentExecution, ResearchRun
from research_engine.db.session import Database

CHECKPOINT_SECONDS = 5.0


def utc_now() -> datetime:
    return datetime.now(UTC)


def active_elapsed(run: ResearchRun, now: datetime | None = None) -> float | None:
    """Read-only display estimate; a running driver's own clock is monotonic."""
    if run.active_seconds is None:
        return None
    pending = (
        max(0.0, ((now or utc_now()) - run.active_started_at).total_seconds())
        if run.active_started_at
        else 0.0
    )
    # Do not display driver downtime as active work after an abrupt process loss.
    return run.active_seconds + min(CHECKPOINT_SECONDS, pending)


def wall_elapsed(run: ResearchRun, now: datetime | None = None) -> float:
    return max(0.0, ((run.ended_at or now or utc_now()) - run.started_at).total_seconds())


def timing_summary(run: ResearchRun, now: datetime | None = None) -> dict[str, object]:
    active = active_elapsed(run, now)
    limit = float(run.settings.get("limits", {}).get("max_seconds", 0))
    return {
        "execution_limit_basis": "active_processing"
        if active is not None
        else "legacy_elapsed_time",
        "active_processing_seconds": active,
        "wall_elapsed_seconds": wall_elapsed(run, now),
        "active_time_limit_seconds": limit,
        "remaining_active_seconds": max(0.0, limit - active) if active is not None else None,
        "timing_recovery": run.provenance.get("active_time_recovery"),
    }


def interval_union_seconds(intervals: list[tuple[datetime, datetime]]) -> float:
    total = 0.0
    previous_end: datetime | None = None
    for start, end in sorted(intervals):
        if end <= start:
            continue
        total += max(0.0, (end - max(start, previous_end or start)).total_seconds())
        previous_end = max(end, previous_end or end)
    return total


async def assert_runtime_ready(database: Database) -> None:
    async with database.transaction() as session:
        count = await session.scalar(
            text(
                "SELECT count(*) FROM information_schema.columns WHERE table_schema='research' AND table_name='runs' AND column_name IN ('active_seconds','active_started_at')"
            )
        )
        if count != 2:
            raise ValueError(
                "Active processing time schema is missing; run research-engine db migrate"
            )


class ActiveRunClock:
    def __init__(
        self,
        database: Database,
        run_id: uuid.UUID,
        *,
        monotonic: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = utc_now,
        interval: float = CHECKPOINT_SECONDS,
    ) -> None:
        self.database, self.run_id = database, run_id
        self.monotonic, self.now, self.interval = monotonic, now, interval
        self._lock = asyncio.Lock()
        self._last: float | None = None
        self._total = 0.0
        self._heartbeat: asyncio.Task[None] | None = None

    async def start(self) -> None:
        async with self._lock:
            if self._last is not None:
                return
            async with self.database.transaction() as session:
                run = await session.scalar(
                    select(ResearchRun).where(ResearchRun.id == self.run_id).with_for_update()
                )
                if run is None:
                    raise ValueError("Unknown research run")
                if run.active_seconds is None:
                    # Legacy active runs have no clock. Recover only measured operation
                    # intervals, never infer processing from hours spent waiting for review.
                    operations = list(
                        await session.scalars(
                            select(AgentExecution).where(AgentExecution.run_id == run.id)
                        )
                    )
                    intervals = [
                        (e.updated_at - timedelta(seconds=e.duration_seconds), e.updated_at)
                        for e in operations
                        if e.duration_seconds is not None and e.duration_seconds > 0
                    ]
                    run.active_seconds = interval_union_seconds(intervals)
                    run.provenance = {
                        **run.provenance,
                        "active_time_recovery": {
                            "basis": "legacy_measured_operation_intervals",
                            "unmeasured_legacy_processing": True,
                        },
                    }
                elif run.active_started_at is not None:
                    # A previous owner disappeared while active. Its checkpointed work
                    # remains charged; conservatively add at most one checkpoint tail,
                    # rather than counting the entire disconnected/approval interval.
                    tail = min(
                        self.interval,
                        max(0.0, (self.now() - run.active_started_at).total_seconds()),
                    )
                    run.active_seconds += tail
                    run.provenance = {
                        **run.provenance,
                        "active_time_recovery": {
                            "basis": "last_checkpoint_plus_uncertain_tail",
                            "uncertain_tail_seconds": tail,
                        },
                    }
                self._total = run.active_seconds
                run.active_started_at = self.now()
            self._last = self.monotonic()
            self._heartbeat = asyncio.create_task(self._keep_time())

    async def _keep_time(self) -> None:
        while True:
            await asyncio.sleep(self.interval)
            await self.checkpoint()

    async def checkpoint(self, *, stop: bool = False) -> None:
        async with self._lock:
            if self._last is None:
                return
            measured = self.monotonic()
            total = self._total + max(0.0, measured - self._last)
            async with self.database.transaction() as session:
                run = await session.scalar(
                    select(ResearchRun).where(ResearchRun.id == self.run_id).with_for_update()
                )
                if run is None:
                    raise ValueError("Unknown research run")
                run.active_seconds = total
                run.active_started_at = None if stop else self.now()
            self._total, self._last = total, None if stop else measured

    async def elapsed(self) -> float:
        async with self._lock:
            if self._heartbeat and self._heartbeat.done() and not self._heartbeat.cancelled():
                self._heartbeat.result()  # Do not dispatch work if checkpointing failed.
            return self._total + (
                max(0.0, self.monotonic() - self._last) if self._last is not None else 0.0
            )

    async def pause(self) -> None:
        heartbeat, self._heartbeat = self._heartbeat, None
        failure: Exception | None = None
        if heartbeat:
            heartbeat.cancel()
            try:
                await heartbeat
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                failure = exc
        await self.checkpoint(stop=True)
        if failure:
            raise failure
