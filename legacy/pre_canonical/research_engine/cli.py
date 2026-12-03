"""CLI-first operations. Live API calls occur only in explicit live runs/tests."""

from __future__ import annotations

import asyncio
import importlib.metadata
import json
import os
import shutil
import sys
import uuid
from collections.abc import Coroutine
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import typer
from alembic import command
from alembic.config import Config as AlembicConfig
from dotenv import load_dotenv
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from pydantic import ValidationError
from rich.console import Console
from sqlalchemy import select, text

from research_engine.config import Configuration, Settings, load_configuration
from research_engine.db.models import (
    AuditEvent,
    DocumentationEvent,
    HumanReview,
    InvestigationPlan,
    ProjectDocument,
    ResearchAssessment,
    ResearchBudget,
    ResearchDomain,
    ResearchProject,
    ResearchRun,
    ResearchTask,
)
from research_engine.db.session import Database
from research_engine.observability import configure_logging
from research_engine.providers.openai import StructuredProvider
from research_engine.services.documentation import DocumentationService, DocumentGenerationError
from research_engine.services.documents import DocumentStore
from research_engine.services.importing import import_project
from research_engine.services.reporting import export_project, json_value, row_dict
from research_engine.services.reviews import resolve_review
from research_engine.services.tasks import TaskRepository
from research_engine.workers.gpt_researcher import GPTResearcherWorker
from research_engine.workers.synthetic import SyntheticAgents, SyntheticWorker
from research_engine.workflow.engine import Engine

app = typer.Typer(no_args_is_help=True, pretty_exceptions_enable=False)
console = Console()
for_group: dict[str, typer.Typer] = {}
for group_name in (
    "db",
    "models",
    "project",
    "task",
    "run",
    "review",
    "budget",
    "smoke",
    "documents",
    "domain",
    "plan",
    "assessment",
):
    group = typer.Typer(no_args_is_help=True)
    app.add_typer(group, name=group_name)
    for_group[group_name] = group


def execute(coroutine: Coroutine[Any, Any, Any]) -> Any:
    try:
        return asyncio.run(coroutine)
    except ValidationError as exc:
        console.print(
            "[red]Invalid configuration: "
            + "; ".join(
                ".".join(str(v) for v in item["loc"]) + ": " + item["msg"]
                for item in exc.errors(include_input=False, include_url=False)
            )
            + "[/red]"
        )
        raise typer.Exit(2) from None
    except DocumentGenerationError as exc:
        console.print(
            f"[red]{exc}. Inspect documents events and retry after fixing the document policy or store.[/red]"
        )
        raise typer.Exit(1) from None
    except (ValueError, OSError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(2) from None
    except Exception as exc:
        # DB/SDK messages may contain credentials or document content.
        console.print(
            f"[red]Operation failed ({type(exc).__name__}). Run doctor and check configuration.[/red]"
        )
        raise typer.Exit(1) from None


def show(value: Any) -> None:
    console.print_json(json.dumps(value, default=json_value))


def identifier(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError:
        raise typer.BadParameter("Expected a UUID") from None


async def init_checkpoints(settings: Settings) -> None:
    async with AsyncPostgresSaver.from_conn_string(settings.checkpoint_url) as saver:
        await saver.setup()


@for_group["db"].command("init")
def db_init() -> None:
    """Apply application migrations and initialise isolated graph checkpoint tables."""
    db_migrate()
    execute(init_checkpoints(Settings()))
    console.print("Database and checkpoints initialised")


@for_group["db"].command("migrate")
def db_migrate() -> None:
    try:
        command.upgrade(AlembicConfig("alembic.ini"), "head")
    except Exception as exc:
        console.print(f"[red]Migration failed ({type(exc).__name__})[/red]")
        raise typer.Exit(1) from None


@app.command()
def doctor(
    profile: str | None = typer.Option(None, help="economy, balanced, deep or comprehensive"),
) -> None:
    """Check dependencies, configuration and database. No paid API calls."""

    async def work() -> bool:
        issues = []
        settings = Settings()
        config = load_configuration(settings.config_dir, profile or settings.execution_profile)
        console.print(
            f"Python {sys.version.split()[0]}; uv: {bool(shutil.which('uv'))}; docker: {bool(shutil.which('docker'))}"
        )
        for package in (
            "sqlalchemy",
            "alembic",
            "langgraph",
            "langgraph-checkpoint-postgres",
            "gpt-researcher",
            "openai",
        ):
            console.print(f"{package}: {importlib.metadata.version(package)}")
        database = Database(settings.database_url)
        try:
            async with database.engine.connect() as connection:
                await connection.execute(text("SELECT 1"))
                ready = await connection.scalar(
                    text(
                        "SELECT to_regclass('research.projects') IS NOT NULL AND to_regclass('checkpoints.checkpoints') IS NOT NULL AND to_regclass('research.document_revisions') IS NOT NULL AND to_regclass('research.task_domains') IS NOT NULL AND (SELECT count(*) FROM information_schema.columns WHERE table_schema='research' AND table_name='runs' AND column_name IN ('active_seconds','active_started_at')) = 2"
                    )
                )
                if not ready:
                    issues.append("Run research-engine db init")
        except Exception:
            issues.append("Database unavailable; run docker compose up -d --wait")
        finally:
            await database.close()
        if not config.models:
            console.print("Live providers unconfigured; synthetic execution remains available")
        for name, model in config.models.items():
            if not os.getenv(model.api_key_env):
                issues.append(f"{name}: missing {model.api_key_env}")
        search_present = bool(os.getenv(config.search.api_key_env, "").strip())
        console.print(
            f"Search: {config.search.provider}; {config.search.api_key_env}: {'present' if search_present else 'missing'}"
        )
        if config.research.source in {"web", "hybrid"} and not search_present:
            issues.append(f"Missing search credential: {config.search.api_key_env}")
        console.print(
            f"Execution profile: {config.execution_profile or 'custom'}; worker network opt-in: {config.research.allow_unrestricted_worker_network}"
        )
        from research_engine.workers.configuration import build_worker_configuration

        if config.models:
            build_worker_configuration(config)
        for issue in issues:
            console.print(f"[yellow]{issue}[/yellow]")
        console.print("No provider requests were made")
        return not issues

    if not execute(work()):
        raise typer.Exit(1)


@for_group["models"].command("check")
def models_check(
    connect: bool = typer.Option(False, help="Explicit paid two-provider smoke, $5 allocation"),
    catalogue: bool = typer.Option(
        False, help="Unpaid current availability, pricing and parameter catalogue GET checks"
    ),
    profile: str | None = typer.Option(None),
    output: Path | None = typer.Option(None, help="Save sanitized catalogue verification metadata"),
) -> None:
    async def work() -> None:
        settings = Settings()
        config = load_configuration(settings.config_dir, profile or settings.execution_profile)
        if not config.models:
            raise ValueError("No model profiles configured")
        for name, model in config.models.items():
            model.key()
            console.print(
                f"{name}: {model.provider}/{model.model}; reasoning={model.reasoning_effort}; structured={model.structured_output}; approval_required={model.requires_approval}"
            )
        if catalogue:
            from research_engine.providers.catalogue import check_catalogues

            snapshot = await check_catalogues(config)
            if output:
                output.parent.mkdir(parents=True, exist_ok=True)
                await asyncio.to_thread(output.write_text, json.dumps(snapshot, indent=2) + "\n")
            console.print(
                f"Current catalogue checks passed for {len(config.models)} profiles; no inference requests"
            )
        if connect:
            from decimal import Decimal

            from research_engine.services.smoke import run_smoke

            show(await run_smoke(settings, config, "connectivity", Decimal("5"), allow_paid=True))
        if not connect and not catalogue:
            console.print(
                "Local configuration valid. No provider requests. Use --catalogue for unpaid catalogue validation."
            )

    execute(work())


@for_group["smoke"].command("plan")
def smoke_plan_command(
    stage: str = "connectivity",
    profile: str = "economy",
    budget_usd: float = typer.Option(5, min=0.01),
) -> None:
    from decimal import Decimal

    from research_engine.services.smoke import SmokeStage, smoke_plan

    if stage not in {"connectivity", "retrieval"}:
        raise typer.BadParameter("Stage must be connectivity or retrieval")
    settings = Settings()
    show(
        smoke_plan(
            load_configuration(settings.config_dir, profile),
            cast(SmokeStage, stage),
            Decimal(str(budget_usd)),
        )
    )


@for_group["smoke"].command("run")
def smoke_run_command(
    stage: str = "connectivity",
    profile: str = "economy",
    budget_usd: float = typer.Option(..., min=0.01),
    allow_paid: bool = False,
) -> None:
    async def work() -> None:
        from decimal import Decimal

        from research_engine.services.smoke import SmokeStage, run_smoke

        if stage not in {"connectivity", "retrieval"}:
            raise ValueError("Stage must be connectivity or retrieval")
        settings = Settings()
        config = load_configuration(settings.config_dir, profile)
        show(
            await run_smoke(
                settings,
                config,
                cast(SmokeStage, stage),
                Decimal(str(budget_usd)),
                allow_paid=allow_paid,
            )
        )

    execute(work())


@for_group["project"].command("create")
def project_create(
    name: str = typer.Option("", help="Project name when not importing a spec"),
    description: str = "",
    spec: Path | None = typer.Option(None, exists=True),
) -> None:
    async def work() -> None:
        settings = Settings()
        database = Database(settings.database_url)
        try:
            if spec:
                project = await import_project(database, spec, DocumentStore(settings.storage_dir))
            else:
                if not name.strip():
                    raise ValueError("Provide --name or --spec")
                async with database.transaction() as session:
                    project = ResearchProject(name=name, description=description)
                    session.add(project)
                    await session.flush()
            show(row_dict(project))
        finally:
            await database.close()

    execute(work())


async def list_records(model: Any, project_id: str | None = None) -> None:
    database = Database(Settings().database_url)
    try:
        async with database.transaction() as session:
            query = select(model)
            if project_id:
                query = query.where(model.project_id == identifier(project_id))
            rows = await session.scalars(query.order_by(model.created_at))
            show([row_dict(row) for row in rows])
    finally:
        await database.close()


async def show_record(model: Any, record_id: str, project_id: str | None = None) -> None:
    database = Database(Settings().database_url)
    try:
        async with database.transaction() as session:
            query = select(model).where(model.id == identifier(record_id))
            if project_id:
                query = query.where(model.project_id == identifier(project_id))
            row = await session.scalar(query)
            if row is None:
                raise ValueError("Record not found")
            show(row_dict(row))
    finally:
        await database.close()


@for_group["project"].command("list")
def project_list() -> None:
    execute(list_records(ResearchProject))


@for_group["project"].command("show")
def project_show(project_id: str) -> None:
    execute(show_record(ResearchProject, project_id))


@for_group["task"].command("add")
def task_add(
    project_id: str,
    question: str,
    priority: int = typer.Option(50, min=0, max=100),
    cost: float = typer.Option(1, min=0.000001),
    depends_on: list[str] = typer.Option([]),
    criteria: str = "Source-backed answer or explicit blocker",
    domain: list[str] = typer.Option([], help="Project domain UUID; repeat for multiple domains"),
) -> None:
    async def work() -> None:
        from decimal import Decimal

        database = Database(Settings().database_url)
        try:
            async with database.transaction() as session:
                repo = TaskRepository(session, identifier(project_id))
                task, created = await repo.add(
                    question,
                    priority=priority,
                    estimated_cost=Decimal(str(cost)),
                    completion_criteria=criteria,
                    domain_ids=[identifier(key) for key in domain] or None,
                )
                for dependency in depends_on:
                    await repo.depend(task.id, identifier(dependency))
                show({"created": created, "task": row_dict(task)})
        finally:
            await database.close()

    execute(work())


@for_group["task"].command("list")
def task_list(project_id: str) -> None:
    execute(list_records(ResearchTask, project_id))


@for_group["task"].command("show")
def task_show(project_id: str, task_id: str) -> None:
    execute(show_record(ResearchTask, task_id, project_id))


async def drive_run(
    project_id: str | None,
    run_id: str | None,
    synthetic: bool,
    review: bool = False,
    profile: str | None = None,
    approved_models: list[str] | None = None,
) -> None:
    settings = Settings()
    database = Database(settings.database_url)
    try:
        if run_id:
            async with database.transaction() as session:
                run = await session.get(ResearchRun, identifier(run_id))
                if run is None:
                    raise ValueError("Unknown run")
                config = Configuration.model_validate(run.settings)
                synthetic = run.mode == "synthetic"
        else:
            config = load_configuration(settings.config_dir, profile or settings.execution_profile)
            if synthetic:
                config.workflow.require_human_review = review
        for name in approved_models or []:
            if name not in config.models or not config.models[name].requires_approval:
                raise ValueError(
                    "--approve-model must name an approval-required configured profile"
                )
        if not synthetic:
            required = {
                "director",
                "researcher",
                "extractor",
                "verifier",
                "critic",
                "analyst",
                "synthesis",
            }
            if required - config.agents.keys():
                raise ValueError("Configure all model agent assignments before a live run")
            for model in config.models.values():
                model.key()
        engine = Engine(
            database,
            settings,
            config,
            SyntheticWorker() if synthetic else GPTResearcherWorker(config),
            SyntheticAgents(review=review)
            if synthetic
            else StructuredProvider(
                config, settings.prompt_dir, approved_profiles=frozenset(approved_models or [])
            ),
        )
        if not run_id:
            run = await engine.create_run(
                identifier(project_id or ""), mode="synthetic" if synthetic else "live"
            )
            console.print(f"Run: {run.id}")
        else:
            assert run is not None
        if approved_models:
            async with database.transaction() as session:
                session.add(
                    AuditEvent(
                        project_id=run.project_id,
                        run_id=run.id,
                        actor="human",
                        event="premium_model_approved",
                        details={
                            "profiles": approved_models,
                            "scope": "this driver invocation",
                            "automatic_escalation": False,
                        },
                    )
                )
        await engine.invoke(run.id, resume=bool(run_id))
        await show_record(ResearchRun, str(run.id))
        from research_engine.services.run_diagnostics import run_diagnostics

        diagnostics = await run_diagnostics(database, run.id)
        for failed in diagnostics["executions"]:
            if failed.get("status") == "failed" and failed.get("task_id"):
                failure = failed.get("failure") or {}
                console.print(
                    f"Task {failed['task_id']} failed: {failure.get('category', failed.get('error'))}; last stage: {failure.get('stage', 'not recorded')}. {failure.get('message', '')} Inspect research-engine run diagnostics {run.id} and the output_artifact before retrying."
                )
        if diagnostics["status"] == "failed":
            failure = diagnostics.get("failure") or {}
            raise ValueError(
                f"Run {run.id} failed: {failure.get('message', diagnostics['stop_reason'])} Inspect: research-engine run diagnostics {run.id}. Terminal failed runs cannot resume. After approval, restart: {diagnostics['restart_command']}"
            )
    finally:
        await database.close()


@for_group["run"].command("start")
def run_start(
    project_id: str,
    synthetic: bool = typer.Option(False, help="Use deterministic fixtures without API calls"),
    human_review: bool = False,
    profile: str | None = typer.Option(None, help="economy, balanced, deep or comprehensive"),
    approve_model: list[str] = typer.Option(
        [],
        help="Explicitly approve a premium profile for this invocation; does not change assignments",
    ),
) -> None:
    execute(drive_run(project_id, None, synthetic, human_review, profile, approve_model))


@for_group["run"].command("resume")
def run_resume(run_id: str, approve_model: list[str] = typer.Option([])) -> None:
    execute(drive_run(None, run_id, False, approved_models=approve_model))


@for_group["run"].command("status")
def run_status(run_id: str) -> None:
    execute(show_record(ResearchRun, run_id))


async def control_run(run_id: str, status: str) -> None:
    database = Database(Settings().database_url)
    try:
        async with database.transaction() as session:
            candidate = await session.get(ResearchRun, identifier(run_id))
            if candidate is None:
                raise ValueError("Unknown run")
            await TaskRepository(session, candidate.project_id).project_lock()
            run = await session.scalar(
                select(ResearchRun)
                .where(ResearchRun.id == identifier(run_id))
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if run is None or run.status not in {"created", "running", "paused", "review"}:
                raise ValueError("Run is not active")
            if status == "cancelled":
                from research_engine.services.budgets import BudgetManager
                from research_engine.services.tasks import transition

                running = list(
                    await session.scalars(
                        select(ResearchTask).where(
                            ResearchTask.project_id == run.project_id,
                            ResearchTask.status == "running",
                        )
                    )
                )
                for task in running:
                    if task.provenance.get("run_id") == str(run.id):
                        await BudgetManager(session, run.project_id).settle(
                            run.id,
                            task.id,
                            Decimal(str(task.provenance.get("reservation", task.estimated_cost))),
                            Decimal(str(task.provenance.get("reservation", task.estimated_cost))),
                            operation_key=f"{task.id}:attempt:{task.attempt_count}",
                            provider="unknown",
                            cost_kind="estimated",
                        )
                        transition(task, "cancelled")
            run.status = status
            run.stop_reason = "human_" + status
            if status == "cancelled":
                from research_engine.services.runtime import utc_now

                run.ended_at = utc_now()
            session.add(
                AuditEvent(
                    project_id=run.project_id, run_id=run.id, actor="human", event="run_" + status
                )
            )
            console.print(f"Run {status}; in-flight operations finish at the next task boundary")
    finally:
        await database.close()


@for_group["run"].command("pause")
def run_pause(run_id: str) -> None:
    execute(control_run(run_id, "paused"))


@for_group["run"].command("cancel")
def run_cancel(run_id: str) -> None:
    execute(control_run(run_id, "cancelled"))


@for_group["review"].command("list")
def review_list(project_id: str) -> None:
    execute(list_records(HumanReview, project_id))


@for_group["review"].command("resolve")
def review_resolve(
    review_id: str,
    action: str,
    note: str = typer.Option(...),
    modification: str | None = None,
    investigation: str | None = None,
    investigation_task_id: str | None = None,
) -> None:
    async def work() -> None:
        database = Database(Settings().database_url)
        try:
            await resolve_review(
                database,
                identifier(review_id),
                action,
                note=note,
                modification=modification,
                investigation=investigation,
                investigation_task_id=identifier(investigation_task_id)
                if investigation_task_id
                else None,
            )
            from research_engine.services.documentation import DocumentationService

            async with database.transaction() as session:
                review_record = await session.get(HumanReview, identifier(review_id))
                assert review_record
                review_project_id = review_record.project_id
            settings = Settings()
            defaults = load_configuration(
                settings.config_dir, settings.execution_profile
            ).documentation
            await DocumentationService(database, settings.artifact_dir, defaults).process_pending(
                review_project_id
            )
            console.print(
                "Human resolution recorded and affected documents updated; use run resume to continue"
            )
        finally:
            await database.close()

    execute(work())


@for_group["budget"].command("show")
def budget_show(project_id: str) -> None:
    execute(list_records(ResearchBudget, project_id))


@app.command("export")
def export_command(
    project_id: str,
    output: Path = typer.Option(...),
    format: str = "markdown",
    redistribution: bool = False,
) -> None:
    async def work() -> None:
        if format not in {"markdown", "json"}:
            raise ValueError("Export format must be markdown or json")
        database = Database(Settings().database_url)
        try:
            await export_project(
                database, identifier(project_id), output, format, redistribution=redistribution
            )
            console.print(str(await asyncio.to_thread(output.resolve)))
        finally:
            await database.close()

    execute(work())


@for_group["domain"].command("add")
def domain_add(project_id: str, name: str) -> None:
    async def work() -> None:
        from research_engine.services.domains import ensure_domain

        database = Database(Settings().database_url)
        try:
            async with database.transaction() as session:
                project = identifier(project_id)
                await TaskRepository(session, project).project_lock()
                row = await ensure_domain(session, project, name)
                show(row_dict(row))
        finally:
            await database.close()

    execute(work())


@for_group["domain"].command("list")
def domain_list(project_id: str) -> None:
    execute(list_records(ResearchDomain, project_id))


@for_group["task"].command("domains")
def task_domains(project_id: str, task_id: str, domain: list[str] = typer.Option(...)) -> None:
    async def work() -> None:
        from research_engine.services.domains import assign_domains

        database = Database(Settings().database_url)
        try:
            async with database.transaction() as session:
                project, task = identifier(project_id), identifier(task_id)
                repo = TaskRepository(session, project)
                await repo.project_lock()
                await repo.get(task)
                await assign_domains(session, project, task, [identifier(key) for key in domain])
            service = document_service(database)
            await service.request(project, reason="Research domain membership changed")
            await service.process_pending(project)
            console.print("Task domains and affected documents updated")
        finally:
            await database.close()

    execute(work())


def document_service(database: Database) -> DocumentationService:
    from research_engine.services.documentation import DocumentationService

    settings = Settings()
    defaults = load_configuration(settings.config_dir, settings.execution_profile).documentation
    return DocumentationService(database, settings.artifact_dir, defaults)


@for_group["documents"].command("list")
def documents_list(project_id: str) -> None:
    async def work() -> None:
        from research_engine.db.models import DocumentRevision

        database = Database(Settings().database_url)
        try:
            async with database.transaction() as session:
                documents = list(
                    await session.scalars(
                        select(ProjectDocument)
                        .where(ProjectDocument.project_id == identifier(project_id))
                        .order_by(ProjectDocument.document_type, ProjectDocument.scope_key)
                    )
                )
                rows = []
                for document in documents:
                    latest = await session.scalar(
                        select(DocumentRevision)
                        .where(
                            DocumentRevision.project_id == document.project_id,
                            DocumentRevision.document_id == document.id,
                        )
                        .order_by(DocumentRevision.revision.desc())
                        .limit(1)
                    )
                    rows.append(
                        {
                            **row_dict(document),
                            "latest_revision": latest.revision if latest else None,
                            "title": latest.title if latest else None,
                            "last_generated_at": latest.created_at if latest else None,
                        }
                    )
                show(rows)
        finally:
            await database.close()

    execute(work())


@for_group["documents"].command("history")
def documents_history(project_id: str, document_id: str) -> None:
    async def work() -> None:
        database = Database(Settings().database_url)
        try:
            records = await document_service(database).history(
                identifier(project_id), identifier(document_id)
            )
            show(
                [
                    {key: value for key, value in record.items() if key != "manifest"}
                    for record in records
                ]
            )
        finally:
            await database.close()

    execute(work())


@for_group["documents"].command("show")
def documents_show(
    project_id: str,
    document_id: str,
    revision: int | None = typer.Option(None, min=1),
    format: str = "markdown",
    output: Path | None = None,
) -> None:
    async def work() -> None:
        database = Database(Settings().database_url)
        try:
            content = await document_service(database).read(
                identifier(project_id), identifier(document_id), revision=revision, format=format
            )
            if output:
                output.parent.mkdir(parents=True, exist_ok=True)
                await asyncio.to_thread(output.write_text, content)
                console.print(str(output))
            else:
                console.print(content, markup=False, highlight=False)
        finally:
            await database.close()

    execute(work())


@for_group["documents"].command("configure")
def documents_configure(project_id: str, policy: Path = typer.Option(..., exists=True)) -> None:
    async def work() -> None:
        import yaml

        override = yaml.safe_load(await asyncio.to_thread(policy.read_text)) or {}
        database = Database(Settings().database_url)
        try:
            configured = override.get("documentation", override)
            if not isinstance(configured, dict):
                raise ValueError("Documentation policy must be a mapping")
            await document_service(database).configure(identifier(project_id), configured)
            console.print(
                "Project documentation policy saved; refresh now or apply at the next research wave"
            )
        finally:
            await database.close()

    execute(work())


@for_group["documents"].command("refresh")
def documents_refresh(project_id: str) -> None:
    async def work() -> None:
        database = Database(Settings().database_url)
        try:
            service = document_service(database)
            await service.request(identifier(project_id))
            revisions = await service.process_pending(identifier(project_id))
            show({"new_revisions": [str(key) for key in revisions], "paid_calls": 0})
        finally:
            await database.close()

    execute(work())


@for_group["documents"].command("milestone")
def documents_milestone(
    project_id: str, name: str = typer.Option(...), reason: str = typer.Option(...)
) -> None:
    async def work() -> None:
        database = Database(Settings().database_url)
        try:
            service = document_service(database)
            await service.request(identifier(project_id), milestone=name, reason=reason)
            revisions = await service.process_pending(identifier(project_id))
            show({"new_revisions": [str(key) for key in revisions], "paid_calls": 0})
        finally:
            await database.close()

    execute(work())


@for_group["documents"].command("events")
def documents_events(project_id: str) -> None:
    execute(list_records(DocumentationEvent, project_id))


@for_group["documents"].command("retry")
def documents_retry(project_id: str, event_id: str) -> None:
    async def work() -> None:
        database = Database(Settings().database_url)
        try:
            revisions = await document_service(database).retry(
                identifier(project_id), identifier(event_id)
            )
            show({"new_revisions": [str(key) for key in revisions], "paid_calls": 0})
        finally:
            await database.close()

    execute(work())


@app.callback()
def main() -> None:
    load_dotenv(override=False)
    configure_logging()
    try:
        settings = Settings()
    except ValidationError:
        console.print(
            "[red]Invalid application settings; inspect environment variables and .env[/red]"
        )
        raise typer.Exit(2) from None
    if not settings.langsmith_tracing:
        os.environ["LANGCHAIN_TRACING_V2"] = "false"
        os.environ["LANGSMITH_TRACING"] = "false"


@for_group["project"].command("schema")
def project_schema(output: Path | None = typer.Option(None)) -> None:
    """Export the project manifest JSON Schema; no database or API calls."""
    from research_engine.services.importing import ProjectSpec

    value = json.dumps(ProjectSpec.model_json_schema(), indent=2)
    if output:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(value + "\n")
        console.print(str(output))
    else:
        console.print(value, markup=False)


@for_group["project"].command("validate")
def project_validate(spec: Path = typer.Argument(..., exists=True)) -> None:
    """Validate trusted configuration without importing or launching research."""
    import yaml

    from research_engine.config import merge_configuration
    from research_engine.documentation_config import DocumentationConfig
    from research_engine.services.importing import ProjectSpec

    def work() -> None:
        parsed = ProjectSpec.model_validate(yaml.safe_load(spec.read_text()))
        policy = DocumentationConfig.model_validate(
            merge_configuration(DocumentationConfig().model_dump(), parsed.documentation)
        )
        if any(d.document_type not in policy.document_types for d in parsed.required_deliverables):
            raise ValueError("Required deliverable references unknown document type")
        for document in parsed.documents:
            path = document if isinstance(document, Path) else Path(document.path)
            if not (spec.parent / path).is_file():
                raise ValueError("Background document does not exist: " + str(path))
        console.print("Project specification and background paths are valid; no research executed")

    async def validate() -> None:
        work()

    execute(validate())


@for_group["plan"].command("list")
def plan_list(project_id: str) -> None:
    execute(list_records(InvestigationPlan, project_id))


@for_group["plan"].command("show")
def plan_show(project_id: str, plan_id: str) -> None:
    execute(show_record(InvestigationPlan, plan_id, project_id))


@for_group["assessment"].command("list")
def assessment_list(project_id: str) -> None:
    execute(list_records(ResearchAssessment, project_id))


@for_group["run"].command("completion")
def run_completion(run_id: str) -> None:
    """Show the persisted distinction between run termination and investigation completion."""

    async def work() -> None:
        database = Database(Settings().database_url)
        try:
            async with database.transaction() as session:
                run = await session.get(ResearchRun, identifier(run_id))
                if run is None:
                    raise ValueError("Unknown run")
                from research_engine.services.runtime import timing_summary

                show(
                    {
                        **run.provenance.get(
                            "completion_assessment",
                            {"investigation_status": "in_progress", "run_status": run.status},
                        ),
                        **timing_summary(run),
                        "run_status": run.status,
                        "stop_reason": run.stop_reason,
                    }
                )
        finally:
            await database.close()

    execute(work())


@for_group["run"].command("diagnostics")
def run_failure_diagnostics(run_id: str) -> None:
    """Inspect safe failure causes, attempts, input artifacts and budget state; no API calls."""
    from research_engine.services.run_diagnostics import run_diagnostics

    async def work() -> None:
        database = Database(Settings().database_url)
        try:
            show(await run_diagnostics(database, identifier(run_id)))
        finally:
            await database.close()

    execute(work())


@for_group["plan"].command("repair")
def plan_repair(
    plan_id: str,
    file: Path = typer.Option(..., exists=True),
    note: str = typer.Option(...),
    validate_only: bool = False,
) -> None:
    """Validate a bounded replacement proposal; submit for human review without inference."""
    import yaml

    from research_engine.services.recovery import submit_repair

    async def work() -> None:
        database = Database(Settings().database_url)
        try:
            show(
                await submit_repair(
                    database,
                    identifier(plan_id),
                    yaml.safe_load(await asyncio.to_thread(file.read_text)),
                    note,
                    validate_only=validate_only,
                )
            )
        finally:
            await database.close()

    execute(work())


@for_group["run"].command("configure-recovery")
def run_configure_recovery(
    run_id: str, profile: str = typer.Option(...), note: str = typer.Option(...)
) -> None:
    """Change an idle run's technical configuration; preserve monetary limits and project spec."""
    from research_engine.services.recovery import configure_recovery

    async def work() -> None:
        settings = Settings()
        database = Database(settings.database_url)
        try:
            await configure_recovery(
                database, identifier(run_id), load_configuration(settings.config_dir, profile), note
            )
            show({"configured": True, "paid_calls_executed": False})
        finally:
            await database.close()

    execute(work())


@for_group["budget"].command("set-limit")
def budget_set_limit(
    run_id: str,
    scope: str = typer.Option(...),
    limit_usd: float = typer.Option(...),
    note: str = typer.Option(...),
    approve_increase: bool = False,
) -> None:
    """Explicit audited budget authorisation. Existing costs and reservations are preserved."""
    from research_engine.services.recovery import set_budget

    async def work() -> None:
        database = Database(Settings().database_url)
        try:
            await set_budget(database, identifier(run_id), scope, limit_usd, note, approve_increase)
            show({"limit_updated": True, "paid_calls_executed": False})
        finally:
            await database.close()

    execute(work())


@for_group["budget"].command("reconcile")
def budget_reconcile(run_id: str) -> None:
    """Inspect actual, estimated, reserved and unknown costs without editing the ledger."""
    from research_engine.services.expenditure import reconcile

    async def work() -> None:
        database = Database(Settings().database_url)
        try:
            show(await reconcile(database, identifier(run_id)))
        finally:
            await database.close()

    execute(work())


@for_group["budget"].command("summary")
def budget_summary(project_id: str, run_id: str | None = None, details: bool = False) -> None:
    """Compact expenditure/exposure summary. Pure reads, no provider calls."""
    from research_engine.services.accounting import financial_summary

    async def work() -> None:
        database = Database(Settings().database_url)
        try:
            async with database.transaction() as session:
                result = await financial_summary(
                    session, identifier(project_id), identifier(run_id) if run_id else None
                )
                if not details:
                    result.pop("entries")
                show(result)
        finally:
            await database.close()

    execute(work())


@for_group["budget"].command("adjust")
def budget_adjust(
    file: Path = typer.Option(..., exists=True),
    apply: bool = False,
    approve_adjustment: bool = False,
) -> None:
    """Preview by default; append an explicitly approved accounting revision with --apply."""
    import yaml

    from research_engine.services.reconciliation import AdjustmentProposal, adjust

    async def work() -> None:
        database = Database(Settings().database_url)
        try:
            payload = yaml.safe_load(await asyncio.to_thread(file.read_text))
            show(
                await adjust(
                    database,
                    AdjustmentProposal.model_validate(payload),
                    apply=apply,
                    approve=approve_adjustment,
                )
            )
        finally:
            await database.close()

    execute(work())


@for_group["budget"].command("provider-usage")
def budget_provider_usage(
    provider: str,
    start: int = typer.Option(...),
    end: int = typer.Option(...),
    provider_project_id: str | None = None,
    api_key_id: str | None = None,
    generation_id: str | None = None,
    output: Path | None = None,
) -> None:
    """Fetch billing metadata only. Does not generate research or update financial records."""
    from research_engine.providers.billing import fetch_usage

    async def work() -> None:
        result = await fetch_usage(
            provider,
            start=start,
            end=end,
            project_id=provider_project_id,
            api_key_id=api_key_id,
            generation_id=generation_id,
        )
        if output:
            await asyncio.to_thread(output.write_text, json.dumps(result, indent=2) + "\n")
        else:
            show(result)

    execute(work())


@for_group["budget"].command("reconcile-generation")
def budget_reconcile_generation(generation_id: str, apply: bool = False) -> None:
    """Read a provider generation receipt; preview or explicitly reconcile its unique ledger owner."""
    from research_engine.providers.billing import fetch_usage
    from research_engine.services.reconciliation import reconcile_generation

    async def work() -> None:
        record = await fetch_usage("openrouter", start=0, end=1, generation_id=generation_id)
        database = Database(Settings().database_url)
        try:
            show(await reconcile_generation(database, generation_id, record, apply=apply))
        finally:
            await database.close()

    execute(work())


@for_group["budget"].command("prepare-recovery")
def budget_prepare_recovery(
    project_id: str, run_id: str, output: Path = typer.Option(...), profile: str = "comprehensive"
) -> None:
    """Write a read-only before/after forecast and human reconciliation proposals."""
    import yaml

    from research_engine.services.recovery_finances import prepare_finances

    async def work() -> None:
        settings = Settings()
        database = Database(settings.database_url)
        try:
            result = await prepare_finances(
                database,
                identifier(project_id),
                identifier(run_id),
                load_configuration(settings.config_dir, profile),
            )
            await asyncio.to_thread(output.mkdir, parents=True, exist_ok=True)
            await asyncio.to_thread(
                (output / "accounting-preview.json").write_text, json.dumps(result, indent=2) + "\n"
            )
            for i, proposal in enumerate(result["adjustment_proposals"], start=1):
                await asyncio.to_thread(
                    (output / f"adjustment-{i}.yaml").write_text,
                    yaml.safe_dump(proposal, sort_keys=False),
                )
            show(
                {
                    "after_preview": result["after_preview"],
                    "ledger_modified": False,
                    "paid_calls_executed": False,
                }
            )
        finally:
            await database.close()

    execute(work())


@for_group["budget"].command("reconcile-search")
def budget_reconcile_search(
    request_id: str,
    start: int = typer.Option(...),
    end: int = typer.Option(...),
    apply: bool = False,
) -> None:
    """Match one request to Tavily logs; refine its estimate without treating credits as dollars."""
    from research_engine.providers.billing import fetch_usage
    from research_engine.services.reconciliation import reconcile_search_request

    async def work() -> None:
        result = await fetch_usage("tavily", start=start, end=end)
        if result.get("possibly_truncated"):
            raise ValueError("Usage logs truncated; use a smaller time window")
        matches = [r for r in result.get("records", []) if r.get("request_id") == request_id]
        if len(matches) != 1:
            raise ValueError(
                "Request receipt not uniquely available; reporting may be delayed or logs restricted"
            )
        database = Database(Settings().database_url)
        try:
            config = load_configuration(Settings().config_dir, Settings().execution_profile)
            show(
                await reconcile_search_request(
                    database,
                    request_id,
                    matches[0],
                    usd_per_credit=Decimal(str(config.accounting.search_usd_per_credit)),
                    apply=apply,
                )
            )
        finally:
            await database.close()

    execute(work())


@for_group["run"].command("recover-processing")
def run_recover_processing(
    run_id: str,
    task: list[str] = typer.Option(
        ..., help="Existing failed task; repeat for both investigations"
    ),
    apply: bool = typer.Option(False, help="Persist recovered claims and source rejection records"),
    allow_paid: bool = typer.Option(
        False, help="Explicitly allow only remaining critic/analyst calls"
    ),
) -> None:
    """Recover archived verification/persistence without rerunning research or extraction."""
    from research_engine.services.processing_recovery import recover_processing

    class NoResearch:
        async def research(self, request: Any) -> Any:
            raise RuntimeError("GPT Researcher is forbidden during processing recovery")

    class NoPaidCalls:
        async def generate(self, role: str, context: dict[str, Any], schema: Any) -> Any:
            raise RuntimeError("Paid calls require --allow-paid")

    async def work() -> None:
        settings = Settings()
        database = Database(settings.database_url)
        try:
            async with database.transaction() as session:
                run = await session.get(ResearchRun, identifier(run_id))
                if run is None:
                    raise ValueError("Unknown research run")
                config = Configuration.model_validate(run.settings)
            agents = (
                StructuredProvider(config, settings.prompt_dir) if allow_paid else NoPaidCalls()
            )
            engine = Engine(database, settings, config, NoResearch(), agents)
            for task_id in task:
                show(
                    await recover_processing(
                        engine, run.id, identifier(task_id), apply=apply, allow_paid=allow_paid
                    )
                )
        finally:
            await database.close()

    execute(work())


@for_group["smoke"].command("acquisition-offline")
def acquisition_offline_command(
    database_url: str = typer.Option(
        ..., help="Explicit isolated local test/offline PostgreSQL URL"
    ),
    output: Path = typer.Option(Path("/tmp/evidence-acquisition-offline")),
) -> None:
    """Run a complete production investigation using recorded HTTP transports only."""
    from research_engine.services.acquisition_offline import validate_offline

    checkpoint = (
        database_url.replace("postgresql+asyncpg:", "postgresql:")
        + "?options=-csearch_path%3Dcheckpoints"
    )
    settings = Settings(
        database_url=database_url,
        checkpoint_url=checkpoint,
        storage_dir=output / "originals",
        artifact_dir=output / "artifacts",
    )
    show(execute(validate_offline(settings, output)))


@for_group["run"].command("recover-acquisition")
def acquisition_recovery_command(
    run_id: str, task_id: str, apply: bool = False, allow_paid: bool = False
) -> None:
    """Inspect/resume an evidence-first task from durable stages; no graph or wave reset."""
    from research_engine.services.acquisition_recovery import recover_acquisition

    async def work() -> None:
        settings = Settings()
        database = Database(settings.database_url)
        try:
            async with database.transaction() as session:
                run = await session.get(ResearchRun, identifier(run_id))
                if run is None:
                    raise ValueError("Unknown research run")
                config = Configuration.model_validate(run.settings)
            engine = Engine(
                database,
                settings,
                config,
                SyntheticWorker(),
                StructuredProvider(config, settings.prompt_dir),
            )
            show(
                await recover_acquisition(
                    engine, run.id, identifier(task_id), apply=apply, allow_paid=allow_paid
                )
            )
        finally:
            await database.close()

    execute(work())


@for_group["smoke"].command("acquisition-plan")
def acquisition_plan_command(
    project_id: str,
    task_id: str,
    output: Path = typer.Option(...),
    profile: str = "comprehensive",
    budget: float = 2,
    language: list[str] = typer.Option([]),
    jurisdiction: list[str] = typer.Option([]),
    permissions: Path | None = typer.Option(None, exists=True),
) -> None:
    """Prepare a reviewable live acceptance manifest. No API calls or project writes."""
    from research_engine.acquisition_config import SourcePermission
    from research_engine.services.acquisition_acceptance import acceptance_plan

    async def work() -> None:
        settings = Settings()
        db = Database(settings.database_url)
        try:
            cfg = load_configuration(settings.config_dir, profile)
            if permissions:
                import yaml

                data = yaml.safe_load(await asyncio.to_thread(permissions.read_text))
                cfg.acquisition.permissions = [
                    SourcePermission.model_validate(p) for p in data.get("permissions", [])
                ]
            plan = await acceptance_plan(
                db,
                identifier(project_id),
                identifier(task_id),
                cfg,
                budget=Decimal(str(budget)),
                languages=language,
                jurisdictions=jurisdiction,
            )
            await asyncio.to_thread(output.parent.mkdir, parents=True, exist_ok=True)
            await asyncio.to_thread(
                output.write_text, json.dumps(plan, indent=2, ensure_ascii=False) + "\n"
            )
            show(
                {
                    "manifest": str(output),
                    "paid_calls_executed": False,
                    "missing_before_live": plan["missing_before_live"],
                }
            )
        finally:
            await db.close()

    execute(work())


@for_group["smoke"].command("acquisition-run")
def acquisition_run_command(
    plan: Path = typer.Argument(..., exists=True), allow_paid: bool = False
) -> None:
    """Execute only the separately approved bounded acceptance manifest."""
    from research_engine.services.acquisition_acceptance import run_acceptance

    async def work() -> None:
        manifest = json.loads(await asyncio.to_thread(plan.read_text))
        show(await run_acceptance(Settings(), manifest, allow_paid=allow_paid))

    execute(work())


@for_group["run"].command("prepare-research")
def prepare_research_command(
    project_id: str,
    task_id: str,
    configuration: Path = typer.Option(..., exists=True),
    note: str = typer.Option(...),
    apply: bool = False,
) -> None:
    """Prepare a genuine history-preserving research-only retry. No provider calls."""
    from research_engine.services.research_continuation import prepare_continuation

    async def work() -> None:
        settings = Settings()
        config = Configuration.model_validate(
            json.loads(await asyncio.to_thread(configuration.read_text))
        )
        database = Database(settings.database_url)
        try:
            show(
                await prepare_continuation(
                    database,
                    settings,
                    identifier(project_id),
                    identifier(task_id),
                    config,
                    note=note,
                    apply=apply,
                )
            )
        finally:
            await database.close()

    execute(work())


@for_group["run"].command("export-research")
def export_research_command(
    run_id: str, output: Path = typer.Option(...), redistribution: bool = False
) -> None:
    """Export research and technical diagnostics separately; no model calls."""
    from research_engine.services.research_exports import export_research_run

    async def work() -> None:
        settings = Settings()
        database = Database(settings.database_url)
        try:
            show(
                {
                    "output": await export_research_run(
                        database,
                        settings,
                        identifier(run_id),
                        output,
                        redistribution=redistribution,
                    ),
                    "paid_calls_executed": False,
                }
            )
        finally:
            await database.close()

    execute(work())
