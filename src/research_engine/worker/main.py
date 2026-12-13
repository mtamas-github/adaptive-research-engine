"""One worker, one active job at a time.

Each step: mark jobs whose worker vanished as ``interrupted`` (never retried), advance
approved-plan sequences, then claim the oldest queued job and run it to its end. A job
runs through ``pipeline.loop.run`` (research) or ``workspace.planning.draft_plan``
(plan drafting) as one driver: the job's owner is also the run's owner, so the
repository's lease, fencing and interrupted-dispatch accounting apply unchanged. The
worker's heartbeat renews both leases and carries a person's cancellation to the run.
The worker decides no research: it never retries paid work and keeps no ledger.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from decimal import Decimal
from pathlib import Path
from typing import Any

import structlog
from sqlalchemy import select

from research_engine.config import Configuration, ModelProfile, Settings, load_configuration
from research_engine.db.models import ExecutionJob, ResearchPlan, ResearchProject
from research_engine.db.session import Database
from research_engine.pipeline.boundary import ModelPort, Role
from research_engine.pipeline.brief_file import LoadedBrief, brief_from_data
from research_engine.pipeline.errors import ConfigError, EngineError, RunCancelled
from research_engine.pipeline.loop import Deps
from research_engine.pipeline.loop import run as run_pipeline
from research_engine.pipeline.repository import Repository, new_owner
from research_engine.workspace import jobs
from research_engine.workspace.planning import draft_plan
from research_engine.workspace.plans import PlanContent, item_states, workspace_of

log = structlog.get_logger("worker")

DepsFactory = Callable[[LoadedBrief, Configuration, Database], Deps]
ModelFactory = Callable[[dict[Role, ModelProfile]], ModelPort]


def production_deps(
    loaded: LoadedBrief, config: Configuration, db: Database, settings: Settings
) -> Deps:
    from research_engine.pipeline.adapters import OpenAIModel, SafeFetch, TavilySearch

    scope = config.acquisition.scope
    return Deps(
        db=db,
        storage_dir=settings.storage_dir,
        profiles=loaded.profiles,
        model=OpenAIModel(loaded.profiles),
        search=TavilySearch(
            config.search.api_key_env,
            depth=config.acquisition.search_depth,
            max_results=config.acquisition.results_per_query,
            preferred_domains=tuple(scope.preferred_domains),
        ),
        fetch=SafeFetch(loaded.brief.source_policy),
        artifact_dir=settings.artifact_dir,
    )


def production_model(profiles: dict[Role, ModelProfile]) -> ModelPort:
    from research_engine.pipeline.adapters import OpenAIModel

    return OpenAIModel(profiles)


@dataclass
class Worker:
    db: Database
    config: Configuration
    anchor: Path  # resolves relative brief paths (the configuration directory)
    deps_factory: DepsFactory
    model_factory: ModelFactory
    heartbeat_seconds: float = 30.0
    poll_seconds: float = 2.0

    async def step(self) -> ExecutionJob | None:
        """One iteration; returns the job it ran, if any."""
        for job_id in await jobs.mark_interrupted(self.db):
            log.warning("job_interrupted", job=str(job_id))
        await self.advance_sequences()
        owner = new_owner()
        job = await jobs.claim(self.db, owner)
        if job is None:
            return None
        log.info("job_claimed", job=str(job.id), kind=job.kind, project=str(job.project_id))
        await self._run(job, owner)
        return job

    async def run_forever(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            ran = await self.step()
            if ran is None:
                try:
                    await asyncio.wait_for(stop.wait(), timeout=self.poll_seconds)
                except TimeoutError:
                    pass

    # ------------------------------------------------------------------ one job

    async def _heartbeat(self, job: ExecutionJob, owner: str) -> None:
        repo = Repository(self.db, owner)
        while True:
            await asyncio.sleep(self.heartbeat_seconds)
            if not await jobs.renew(self.db, job.id, owner):
                return
            await repo.renew()
            if job.run_id is not None and await jobs.cancel_requested(self.db, job.id):
                async with self.db.transaction() as session:
                    await jobs.cancel_run_now(session, job.project_id, job.run_id)

    async def _run(self, job: ExecutionJob, owner: str) -> None:
        heartbeat = asyncio.create_task(self._heartbeat(job, owner))
        try:
            if await jobs.cancel_requested(self.db, job.id):
                raise RunCancelled("Cancelled before the run opened")
            if job.kind == "plan":
                result = await self._plan(job, owner)
            else:
                result = await self._research(job, owner)
            await jobs.finish(self.db, job.id, owner, "completed", result)
        except RunCancelled as error:
            await jobs.finish(self.db, job.id, owner, "cancelled", error=str(error))
        except EngineError as error:  # refused, invalid, provider exhausted
            await jobs.finish(self.db, job.id, owner, "failed", error=str(error)[:2000])
        except Exception as error:  # the worker is a top-level boundary
            log.exception("job_failed", job=str(job.id))
            await jobs.finish(
                self.db,
                job.id,
                owner,
                "failed",
                error=f"Unexpected {type(error).__name__}; see the worker log",
            )
        finally:
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)
            await Repository(self.db, owner).release()

    async def _research(self, job: ExecutionJob, owner: str) -> dict[str, Any]:
        loaded = brief_from_data(job.request["brief"], self.anchor, self.config)
        if loaded.brief.fingerprint() != job.authority.get("fingerprint"):
            raise ConfigError(
                "The job's brief no longer matches the fingerprint it was authorised with"
            )
        deps = replace(self.deps_factory(loaded, self.config, self.db), owner=owner)
        outcome = await run_pipeline(loaded.brief, deps, run_id=job.run_id)
        return {
            "stop": outcome.stop.value,
            "coverage": outcome.coverage,
            "spend_usd": str(outcome.spend_usd),
            "charged_exposure_usd": str(outcome.charged_exposure_usd),
            "report": outcome.report.value,
        }

    async def _plan(self, job: ExecutionJob, owner: str) -> dict[str, Any]:
        assert job.plan_id is not None
        name = job.request["profile"]
        profile = self.config.models[name]
        result = await draft_plan(
            self.db,
            job.plan_id,
            self.model_factory({"planner": profile}),
            profile,
            max_usd=Decimal(job.authority["max_usd"]),
            selected=list(job.request.get("selected") or []),
            instructions=job.request.get("instructions") or "",
            attempt=str(job.id),
            owner=owner,
        )
        return result

    # ------------------------------------------------------------------ sequences

    async def advance_sequences(self) -> None:
        async with self.db.transaction() as session:
            sequences = list(
                await session.scalars(
                    select(ExecutionJob).where(
                        ExecutionJob.kind == "sequence", ExecutionJob.status == "running"
                    )
                )
            )
        for sequence in sequences:
            try:
                async with self.db.transaction() as session:
                    await self._advance(session, sequence.id)
            except EngineError as error:
                log.info("sequence_waiting", job=str(sequence.id), reason=str(error))

    async def _advance(self, session: Any, sequence_id: uuid.UUID) -> None:
        seq = await session.get(ExecutionJob, sequence_id, with_for_update=True)
        if seq is None or seq.status != "running":
            return
        children = list(
            await session.scalars(
                select(ExecutionJob)
                .where(ExecutionJob.sequence_id == seq.id)
                .order_by(ExecutionJob.created_at)
            )
        )
        if any(c.status in jobs.ACTIVE for c in children):
            return

        def pause(reason: str) -> None:
            seq.status, seq.error = "paused", reason
            seq.version += 1

        if children and children[-1].status in {"failed", "interrupted", "cancelled"}:
            last = children[-1]
            pause(f"{last.item_key} {last.status}: {last.error or ''}".strip())
            return
        plan = await session.get(ResearchPlan, seq.plan_id)
        if plan is None or plan.status != "approved":
            pause("The plan revision is no longer the approved one")
            return
        project_ws = workspace_of(await session.get(ResearchProject, plan.project_id))
        started = list((seq.result or {}).get("started") or [])
        states = await item_states(session, plan, project_ws)
        content = PlanContent.model_validate(plan.content)
        approved = [i for i in content.investigations if i.status == "approved"]
        remaining = [i for i in approved if i.key not in started]
        if not remaining:
            seq.status, seq.ended_at, seq.error = "completed", jobs._now(), None
            seq.version += 1
            return
        by_key = {s["key"]: s for s in states}
        candidate = next((i for i in remaining if by_key[i.key]["eligible"]), None)
        if candidate is None:
            waiting = remaining[0]
            pause(f"{waiting.key} is not eligible: " + "; ".join(by_key[waiting.key]["reasons"]))
            return
        committed = Decimal((seq.result or {}).get("committed_usd") or "0")
        cap = Decimal(seq.authority["max_usd"])
        if committed + candidate.limits.max_usd > cap:
            pause(
                f"Aggregate authority: ${committed} committed of ${cap}; "
                f"{candidate.key} needs ${candidate.limits.max_usd}"
            )
            return
        await jobs.submit_plan_item(
            session,
            plan.id,
            candidate.key,
            seq.authority,
            self.config,
            self.anchor,
            f"sequence:{seq.id}:{candidate.key}",
            sequence_id=seq.id,
        )
        seq.result = {
            **(seq.result or {}),
            "committed_usd": str(committed + candidate.limits.max_usd),
            "started": [*started, candidate.key],
        }
        seq.version += 1


def build(settings: Settings | None = None) -> Worker:
    settings = settings or Settings()
    config = load_configuration(settings.config_dir, settings.execution_profile)
    return Worker(
        db=Database(settings.database_url),
        config=config,
        anchor=settings.config_dir / "brief.yaml",
        deps_factory=lambda loaded, cfg, db: production_deps(loaded, cfg, db, settings),
        model_factory=production_model,
    )
