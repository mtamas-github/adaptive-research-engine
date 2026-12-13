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
from typing import Any

import typer
from alembic import command
from alembic.config import Config as AlembicConfig
from dotenv import load_dotenv
from pydantic import ValidationError
from rich.console import Console
from sqlalchemy import select, text

from research_engine.config import Settings, load_configuration
from research_engine.db.models import (
    AuditEvent,
    DocumentationEvent,
    ProjectDocument,
    ResearchDomain,
    ResearchProject,
    ResearchRun,
    ResearchTask,
)
from research_engine.db.session import Database
from research_engine.observability import configure_logging
from research_engine.pipeline.errors import ConfigError
from research_engine.services.documentation import DocumentationService, DocumentGenerationError
from research_engine.services.documents import DocumentStore
from research_engine.services.importing import import_project
from research_engine.services.reporting import export_project, json_value, row_dict
from research_engine.services.tasks import TaskRepository

app = typer.Typer(no_args_is_help=True, pretty_exceptions_enable=False)
console = Console()
for_group: dict[str, typer.Typer] = {}
for group_name in (
    "db",
    "models",
    "project",
    "task",
    "run",
    "budget",
    "documents",
    "domain",
    "investigation",
    "worker",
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


@for_group["db"].command("init")
def db_init() -> None:
    """Apply application migrations."""
    db_migrate()
    console.print("Database initialised")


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
            "openai",
        ):
            console.print(f"{package}: {importlib.metadata.version(package)}")
        database = Database(settings.database_url)
        try:
            async with database.engine.connect() as connection:
                await connection.execute(text("SELECT 1"))
                ready = await connection.scalar(
                    text(
                        "SELECT to_regclass('research.projects') IS NOT NULL AND to_regclass('research.document_revisions') IS NOT NULL AND to_regclass('research.task_domains') IS NOT NULL AND (SELECT count(*) FROM information_schema.columns WHERE table_schema='research' AND table_name='runs' AND column_name IN ('active_seconds','active_started_at')) = 2"
                    )
                )
                if not ready:
                    issues.append("Run research-engine db init")
        except Exception:
            issues.append("Database unavailable; run docker compose up -d --wait")
        finally:
            await database.close()
        if not config.models:
            issues.append("No model profiles configured")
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
            f"Execution profile: {config.execution_profile or 'custom'}; execution protocol: canonical-v1"
        )
        for issue in issues:
            console.print(f"[yellow]{issue}[/yellow]")
        console.print("No provider requests were made")
        return not issues

    if not execute(work()):
        raise typer.Exit(1)


@for_group["models"].command("check")
def models_check(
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
        if not catalogue:
            console.print("Local configuration valid. No provider requests.")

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


@for_group["task"].command("list")
def task_list(project_id: str) -> None:
    execute(list_records(ResearchTask, project_id))


@for_group["task"].command("show")
def task_show(project_id: str, task_id: str) -> None:
    execute(show_record(ResearchTask, task_id, project_id))


@for_group["run"].command("status")
def run_status(run_id: str) -> None:
    execute(show_record(ResearchRun, run_id))


@for_group["run"].command("cancel")
def run_cancel(run_id: str) -> None:
    """Cancel an unfinished run (a waiting programme included); its execution closes."""

    async def work() -> None:
        from research_engine.pipeline.investigations import cancel as cancel_execution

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
                if run is None or run.status not in {
                    "created",
                    "running",
                    "paused",
                    "review",
                    "waiting",
                }:
                    raise ValueError("Run is not active")
                await cancel_execution(session, run)
                session.add(
                    AuditEvent(
                        project_id=run.project_id,
                        run_id=run.id,
                        actor="human",
                        event="run_cancelled",
                    )
                )
                console.print(
                    "Run cancelled. Unsettled calls are charged at their bounds; a driver "
                    "still running stops before its next call."
                )
        finally:
            await database.close()

    execute(work())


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
        Settings()
    except ValidationError:
        console.print(
            "[red]Invalid application settings; inspect environment variables and .env[/red]"
        )
        raise typer.Exit(2) from None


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


@for_group["run"].command("export-research")
def export_research_command(
    run_id: str, output: Path | None = typer.Option(None), redistribution: bool = False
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


pipeline_group = typer.Typer(no_args_is_help=True, help="Factual research pipeline.")
app.add_typer(pipeline_group, name="pipeline")


@pipeline_group.command("run")
def pipeline_run(
    brief_file: Path = typer.Argument(..., exists=True, dir_okay=False),
    run_id: str | None = typer.Option(None, help="Resume this run (same brief and mode)."),
    profile: str | None = typer.Option(None, help="Execution profile for role models."),
    allow_paid: bool = typer.Option(False, help="Required: the run calls paid providers."),
    approve_model: list[str] = typer.Option([], help="Approve an approval-required profile."),
) -> None:
    """Run or resume a factual investigation with the replacement pipeline."""
    execute(_pipeline_run(brief_file, run_id, profile, allow_paid, approve_model))


async def _pipeline_run(
    brief_file: Path,
    run_id: str | None,
    profile: str | None,
    allow_paid: bool,
    approved: list[str],
) -> None:
    from research_engine.pipeline.adapters import OpenAIModel, SafeFetch, TavilySearch
    from research_engine.pipeline.brief_file import load_brief
    from research_engine.pipeline.errors import ConfigError, RunCancelled
    from research_engine.pipeline.loop import Deps
    from research_engine.pipeline.loop import run as run_pipeline

    if not allow_paid:
        raise ValueError("The pipeline calls paid providers; pass --allow-paid to proceed")
    settings = Settings()
    config = load_configuration(settings.config_dir, profile)
    database = Database(settings.database_url)
    try:
        loaded = load_brief(brief_file, config)
        needs = {n for n in loaded.profile_names.values() if config.models[n].requires_approval}
        if needs - set(approved):
            raise ConfigError(
                f"Approve these model profiles first: {sorted(needs - set(approved))}"
            )
        scope = config.acquisition.scope
        deps = Deps(
            db=database,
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
        outcome = await run_pipeline(
            loaded.brief, deps, run_id=identifier(run_id) if run_id else None
        )
    except (ConfigError, RunCancelled) as error:  # refused, owned elsewhere, cancelled
        console.print(f"[red]{error}[/red]")
        raise typer.Exit(2) from None
    finally:
        await database.close()
    report = settings.artifact_dir / "pipeline" / f"{outcome.run_id}.md"
    console.print(f"Run: {outcome.run_id}")
    console.print(outcome.summary())
    console.print(f"Report: {report}")
    if outcome.dossier_markdown:
        console.print(f"Dossier: {report.with_suffix('.dossier.md')}")


# --------------------------------------------------------------------------- investigations
# A person's actions on persistent investigations (programmes and their children).
# Automation never closes, defers, cancels, blocks or reopens one.


async def _investigation_action(task_id: str, action: str, *args: str) -> None:
    from research_engine.pipeline import investigations

    database = Database(Settings().database_url)
    try:
        async with database.transaction() as session:
            task = await getattr(investigations, action)(session, identifier(task_id), *args)
            console.print(f"Investigation {task.id}: {task.status}")
    except ConfigError as error:
        console.print(f"[red]{error}[/red]")
        raise typer.Exit(2) from None
    finally:
        await database.close()


@for_group["investigation"].command("list")
def investigation_list(project_id: str) -> None:
    async def work() -> None:
        database = Database(Settings().database_url)
        try:
            async with database.transaction() as session:
                rows = await session.scalars(
                    select(ResearchTask)
                    .where(
                        ResearchTask.project_id == identifier(project_id),
                        ResearchTask.reason == "investigation",
                    )
                    .order_by(ResearchTask.depth, ResearchTask.created_at)
                )
                for task in rows:
                    record = task.provenance
                    reason = record.get("blocked_reason")
                    console.print(
                        f"{task.id}  {record.get('role')}  {task.status}"
                        + (f" ({reason})" if task.status == "blocked" and reason else "")
                        + f"  coverage {record.get('coverage', 'not_assessed')}  {task.text}"
                    )
        finally:
            await database.close()

    execute(work())


@for_group["investigation"].command("show")
def investigation_show(task_id: str) -> None:
    async def work() -> None:
        database = Database(Settings().database_url)
        try:
            async with database.transaction() as session:
                task = await session.get(ResearchTask, identifier(task_id))
                if task is None or task.provenance.get("kind") != "investigation":
                    raise ConfigError(f"No investigation {task_id}")
                console.print(json.dumps({"status": task.status, **task.provenance}, indent=2))
        except ConfigError as error:
            console.print(f"[red]{error}[/red]")
            raise typer.Exit(2) from None
        finally:
            await database.close()

    execute(work())


@for_group["investigation"].command("approve")
def investigation_approve(task_id: str, usd: str = typer.Option(...)) -> None:
    """Approve a proposed child and authorise one execution of it."""
    execute(_investigation_action(task_id, "approve", usd))


@for_group["investigation"].command("reject")
def investigation_reject(task_id: str) -> None:
    execute(_investigation_action(task_id, "reject"))


@for_group["investigation"].command("defer")
def investigation_defer(task_id: str) -> None:
    execute(_investigation_action(task_id, "defer"))


@for_group["investigation"].command("authorise")
def investigation_authorise(task_id: str, usd: str = typer.Option(...)) -> None:
    """Authorise one more execution of a child investigation."""
    execute(_investigation_action(task_id, "authorise", usd))


@for_group["investigation"].command("close")
def investigation_close(task_id: str) -> None:
    execute(_investigation_action(task_id, "close"))


@for_group["investigation"].command("reopen")
def investigation_reopen(task_id: str) -> None:
    execute(_investigation_action(task_id, "reopen"))


@for_group["investigation"].command("block")
def investigation_block(task_id: str, reason: str = typer.Option(...)) -> None:
    """Block an investigation: awaiting_input or access_blocked."""
    execute(_investigation_action(task_id, "block", reason))


@app.command("serve")
def serve(
    host: str = typer.Option("127.0.0.1", help="Bind address; keep it private."),
    port: int = 8000,
) -> None:
    """Serve the research management dashboard API (and the built frontend)."""
    import uvicorn

    uvicorn.run("research_engine.api.app:default_app", factory=True, host=host, port=port)


@for_group["worker"].command("run")
def worker_run(once: bool = typer.Option(False, help="Run at most one job, then exit.")) -> None:
    """Run the research worker: claims queued dashboard jobs, one at a time."""
    import signal

    from research_engine.worker.main import build

    async def work() -> None:
        worker = build()
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, stop.set)
        try:
            if once:
                await worker.step()
            else:
                console.print("Worker running; Ctrl-C stops it once the current job ends.")
                await worker.run_forever(stop)
        finally:
            await worker.db.close()

    execute(work())
