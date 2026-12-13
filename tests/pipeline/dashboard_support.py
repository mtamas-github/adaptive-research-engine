"""Shared setup for dashboard scenarios: a project workspace, an approved plan, and a
worker wired to boundary fakes (no provider is ever reachable)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pipeline_fakes import FakeWeb, ScriptedModel
from pipeline_harness import handlers

from research_engine.config import Configuration, load_configuration
from research_engine.db.models import ResearchProject
from research_engine.db.session import Database
from research_engine.pipeline.loop import Deps
from research_engine.worker.main import Worker
from research_engine.workspace import plans

CONFIG = Path("config")
ANCHOR = CONFIG / "brief.yaml"


def config() -> Configuration:
    return load_configuration(CONFIG)


def all_models(cfg: Configuration) -> list[str]:
    return sorted(cfg.models)


def authority(cfg: Configuration, max_usd: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"allow_paid": True, "approved_models": all_models(cfg)}
    if max_usd is not None:
        out["max_usd"] = max_usd
    return out


def item(key: str, *, usd: str = "0.50", depends_on: tuple[str, ...] = ()) -> dict[str, Any]:
    return {
        "key": key,
        "title": f"Investigation {key}",
        "question": f"What does the synthetic fixture document about topic {key}?",
        "criteria": [{"id": "c1", "text": f"Documented facts about topic {key}."}],
        "limits": {"max_usd": usd, "max_active_seconds": 300, "max_rounds": 1},
        "depends_on": list(depends_on),
        "status": "proposed",
    }


async def workspace(database: Database, project: ResearchProject) -> None:
    async with database.transaction() as session:
        row = await session.get(ResearchProject, project.id)
        assert row is not None
        ws = plans.Workspace(
            objective="Synthetic objective for offline tests only.",
            scope=plans.PlanScope(jurisdiction="Hungary", languages=["en"]),
        )
        row.settings = {**(row.settings or {}), "workspace": ws.model_dump(mode="json")}


async def approved_plan(
    database: Database, project: ResearchProject, cfg: Configuration, *items: dict[str, Any]
) -> Any:
    await workspace(database, project)
    async with database.transaction() as session:
        content = plans.PlanContent.model_validate(
            {"objective": "Synthetic objective", "investigations": list(items)}
        )
        plan = await plans.create_revision(session, project.id, content, None)
        await session.flush()
        plan_id = plan.id
    async with database.transaction() as session:
        await plans.approve(session, plan_id, cfg, ANCHOR)
    return plan_id


def worker(
    database: Database,
    cfg: Configuration,
    storage: Path,
    model: ScriptedModel | None = None,
    web: FakeWeb | None = None,
) -> Worker:
    scripted = model or ScriptedModel(handlers())
    fake = web or FakeWeb(pages={}, results_by_language={})

    def deps(loaded: Any, _cfg: Configuration, db: Database) -> Deps:
        return Deps(
            db=db,
            storage_dir=storage,
            profiles=loaded.profiles,
            model=scripted,
            search=fake,
            fetch=fake,
        )

    return Worker(
        db=database,
        config=cfg,
        anchor=ANCHOR,
        deps_factory=deps,
        model_factory=lambda _profiles: scripted,
        heartbeat_seconds=0.2,
        poll_seconds=0.05,
    )
