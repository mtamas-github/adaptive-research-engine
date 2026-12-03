"""Transactional documentation outbox and selective immutable document revisions."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from research_engine.config import merge_configuration
from research_engine.db.models import (
    Artifact,
    AuditEvent,
    DocumentationEvent,
    DocumentRevision,
    ProjectDocument,
    ResearchProject,
    ResearchRun,
    ResearchTask,
)
from research_engine.db.session import Database
from research_engine.documentation_config import DocumentationConfig, DocumentType
from research_engine.services.documentation_rendering import (
    build_document_context,
    digest,
    render_document,
    template_text,
)
from research_engine.services.documents import DocumentStore
from research_engine.services.reporting import project_snapshot, publication_snapshot, row_dict
from research_engine.services.tasks import TaskRepository


class DocumentGenerationError(RuntimeError):
    pass


def resolve_policy(
    defaults: DocumentationConfig, project_settings: dict[str, Any]
) -> DocumentationConfig:
    return DocumentationConfig.model_validate(
        merge_configuration(
            defaults.model_dump(mode="json"), project_settings.get("documentation", {})
        )
    )


async def enqueue_documentation(
    session: AsyncSession,
    project_id: uuid.UUID,
    key: str,
    kind: str,
    *,
    run_id: uuid.UUID | None = None,
    task_id: uuid.UUID | None = None,
    payload: dict[str, Any] | None = None,
) -> None:
    if kind not in {
        "task_completed",
        "wave_completed",
        "decision_milestone",
        "research_milestone",
        "manual",
    }:
        raise ValueError("Unknown documentation event")
    await session.execute(
        insert(DocumentationEvent)
        .values(
            project_id=project_id,
            event_key=key,
            kind=kind,
            run_id=run_id,
            task_id=task_id,
            payload=payload or {},
        )
        .on_conflict_do_nothing(index_elements=["project_id", "event_key"])
    )


async def enqueue_wave_documentation(
    session: AsyncSession,
    project_id: uuid.UUID,
    run_id: uuid.UUID,
    wave: int,
    task_ids: list[uuid.UUID],
    defaults: DocumentationConfig,
) -> None:
    project = await session.get(ResearchProject, project_id)
    assert project
    policy = resolve_policy(defaults, project.settings)
    await enqueue_documentation(
        session,
        project_id,
        f"run:{run_id}:wave:{wave}",
        "wave_completed",
        run_id=run_id,
        payload={"wave": wave, "task_ids": [str(t) for t in task_ids]},
    )
    tasks = list(
        await session.scalars(
            select(ResearchTask).where(
                ResearchTask.project_id == project_id,
                ResearchTask.id.in_(task_ids),
                ResearchTask.status == "completed",
            )
        )
    )
    decisions = [key for task in tasks for key in task.provenance.get("decision_proposal_ids", [])]
    if decisions and "decision_proposed" in policy.strategic_milestones:
        await enqueue_documentation(
            session,
            project_id,
            f"run:{run_id}:wave:{wave}:decisions",
            "decision_milestone",
            run_id=run_id,
            payload={"milestone": "decision_proposed", "decision_ids": decisions, "wave": wave},
        )
    if policy.strategic_wave_interval and wave % policy.strategic_wave_interval == 0:
        await enqueue_documentation(
            session,
            project_id,
            f"run:{run_id}:wave:{wave}:checkpoint",
            "research_milestone",
            run_id=run_id,
            payload={"milestone": "wave_checkpoint", "wave": wave},
        )


def document_targets(
    data: dict[str, Any], definition: DocumentType, event: DocumentationEvent
) -> list[str | None]:
    domains = {d["id"]: d["name"] for d in data["domains"]}
    allowed = {
        key for key, name in domains.items() if not definition.domains or name in definition.domains
    }
    if definition.level == "strategic":
        return [None]
    if definition.level == "domain":
        if event.task_id:
            allowed &= {
                link["domain_id"]
                for link in data["task_domains"]
                if link["task_id"] == str(event.task_id)
            }
        return sorted(allowed)
    tasks = {t["id"] for t in data["tasks"] if t["status"] == "completed"}
    if event.task_id:
        tasks = {str(event.task_id)}
    if definition.domains:
        tasks &= {link["task_id"] for link in data["task_domains"] if link["domain_id"] in allowed}
    return sorted(tasks)


class DocumentationService:
    def __init__(
        self, database: Database, artifact_dir: Path, defaults: DocumentationConfig | None = None
    ) -> None:
        self.db, self.store = database, DocumentStore(artifact_dir)
        self.defaults = defaults or DocumentationConfig()

    async def assert_ready(self) -> None:
        async with self.db.transaction() as session:
            ready = await session.scalar(
                text(
                    "SELECT to_regclass('research.project_documents') IS NOT NULL AND to_regclass('research.document_revisions') IS NOT NULL AND to_regclass('research.documentation_events') IS NOT NULL AND to_regclass('research.task_domains') IS NOT NULL"
                )
            )
            if not ready:
                raise ValueError(
                    "Documentation schema is missing; run research-engine db migrate before starting or resuming research"
                )

    async def configure(self, project_id: uuid.UUID, override: dict[str, Any]) -> None:
        async with self.db.transaction() as session:
            await TaskRepository(session, project_id).project_lock()
            project = await session.get(ResearchProject, project_id)
            assert project
            settings = {**project.settings, "documentation": override}
            resolve_policy(self.defaults, settings)
            project.settings = settings
            session.add(
                AuditEvent(
                    project_id=project_id,
                    actor="human",
                    event="documentation_policy_changed",
                    details={"policy_hash": digest(override)},
                )
            )

    async def request(
        self,
        project_id: uuid.UUID,
        *,
        milestone: str | None = None,
        reason: str = "Manual document refresh",
    ) -> str:
        key = "manual:" + str(uuid.uuid4())
        async with self.db.transaction() as session:
            await TaskRepository(session, project_id).project_lock()
            if milestone:
                session.add(
                    AuditEvent(
                        project_id=project_id,
                        actor="human",
                        event="research_milestone_recorded",
                        details={"name": milestone, "reason": reason},
                    )
                )
            await enqueue_documentation(
                session,
                project_id,
                key,
                "research_milestone" if milestone else "manual",
                payload={
                    "milestone": "manual" if milestone else None,
                    "name": milestone,
                    "reason": reason,
                },
            )
        return key

    async def process_pending(
        self, project_id: uuid.UUID, *, task_id: uuid.UUID | None = None
    ) -> list[uuid.UUID]:
        async with self.db.transaction() as session:
            query = select(DocumentationEvent.id).where(
                DocumentationEvent.project_id == project_id,
                DocumentationEvent.status != "completed",
            )
            if task_id is not None:
                query = query.where(DocumentationEvent.task_id == task_id)
            ids = list(
                await session.scalars(
                    query.order_by(DocumentationEvent.created_at, DocumentationEvent.event_key)
                )
            )
        created: list[uuid.UUID] = []
        for event_id in ids:
            created.extend(await self.process_event(project_id, event_id))
        return created

    async def process_event(self, project_id: uuid.UUID, event_id: uuid.UUID) -> list[uuid.UUID]:
        failure: str | None = None
        created: list[uuid.UUID] = []
        async with self.db.transaction() as session:
            await TaskRepository(session, project_id).project_lock()
            event = await session.scalar(
                select(DocumentationEvent)
                .where(
                    DocumentationEvent.project_id == project_id, DocumentationEvent.id == event_id
                )
                .with_for_update()
            )
            if event is None:
                raise ValueError("Documentation event not found in this project")
            if event.status == "completed":
                return []
            project = await session.get(ResearchProject, project_id)
            assert project
            policy = resolve_policy(self.defaults, project.settings)
            if event.attempts >= policy.max_render_attempts:
                raise DocumentGenerationError(
                    "Documentation retries exhausted; fix the template/store and explicitly retry the event"
                )
            event.attempts += 1
            try:
                async with session.begin_nested():
                    if policy.enabled:
                        data = await project_snapshot(
                            self.db, project_id, include_documentation=False
                        )
                        data = publication_snapshot(data)
                        for name, definition in policy.document_types.items():
                            selected_types = event.payload.get("document_types")
                            if selected_types and name not in selected_types:
                                continue
                            event_run = (
                                await session.get(ResearchRun, event.run_id)
                                if event.run_id
                                else None
                            )
                            if (
                                event_run
                                and event_run.settings.get("workflow", {}).get("research_only")
                                and definition.level == "strategic"
                            ):
                                continue
                            if event_run and event_run.settings.get("workflow", {}).get(
                                "research_only"
                            ):
                                definition = definition.model_copy(
                                    update={
                                        "sections": [
                                            section
                                            for section in definition.sections
                                            if section
                                            not in {
                                                "recommendations",
                                                "approved_decisions",
                                                "decision_history",
                                                "opportunities",
                                            }
                                        ]
                                    }
                                )
                            if not definition.enabled or event.kind not in definition.triggers:
                                continue
                            milestone = event.payload.get("milestone")
                            if (
                                definition.level == "strategic"
                                and milestone
                                and milestone != "wave_checkpoint"
                                and milestone not in policy.strategic_milestones
                            ):
                                continue
                            for scope_id in document_targets(data, definition, event):
                                revision = await self._generate(
                                    session,
                                    project_id,
                                    name,
                                    definition,
                                    scope_id,
                                    event,
                                    policy,
                                    data,
                                )
                                if revision:
                                    created.append(revision.id)
                    event.status, event.error = "completed", None
            except Exception as exc:
                created = []
                failure = type(exc).__name__
                event.status, event.error = "failed", failure
                session.add(
                    AuditEvent(
                        project_id=project_id,
                        run_id=event.run_id,
                        task_id=event.task_id,
                        actor="documentation",
                        event="document_generation_failed",
                        details={"event_key": event.event_key, "error_type": failure},
                    )
                )
        if failure:
            raise DocumentGenerationError(
                f"Document generation failed ({failure}); research results and paid-call receipts remain committed"
            )
        return created

    async def _generate(
        self,
        session: AsyncSession,
        project_id: uuid.UUID,
        name: str,
        definition: DocumentType,
        scope_id: str | None,
        event: DocumentationEvent,
        policy: DocumentationConfig,
        data: dict[str, Any],
    ) -> DocumentRevision | None:
        scope_key = f"{definition.level}:{scope_id or project_id}"
        document = await session.scalar(
            select(ProjectDocument).where(
                ProjectDocument.project_id == project_id,
                ProjectDocument.document_type == name,
                ProjectDocument.scope_key == scope_key,
            )
        )
        if document:
            handled = await session.scalar(
                select(DocumentRevision.id).where(
                    DocumentRevision.document_id == document.id,
                    DocumentRevision.event_key == event.event_key,
                )
            )
            if handled:
                return None
        context, dependencies = build_document_context(data, definition, scope_id)
        template = template_text(policy.templates, definition.template)
        template_hash = digest({"body": template, "title": definition.title})
        input_hash = digest(
            {"context": context, "dependencies": dependencies, "template_hash": template_hash}
        )
        latest = (
            await session.scalar(
                select(DocumentRevision)
                .where(DocumentRevision.document_id == document.id)
                .order_by(DocumentRevision.revision.desc())
                .limit(1)
            )
            if document
            else None
        )
        if latest and latest.input_hash == input_hash:
            return None
        title, markdown = render_document(context, definition, template)
        if document is None:
            document = ProjectDocument(
                project_id=project_id,
                document_type=name,
                level=definition.level,
                scope_key=scope_key,
                task_id=uuid.UUID(scope_id)
                if definition.level == "investigation" and scope_id
                else None,
                domain_id=uuid.UUID(scope_id)
                if definition.level == "domain" and scope_id
                else None,
            )
            session.add(document)
            await session.flush()
        number = latest.revision + 1 if latest else 1
        manifest = {
            "schema_version": 1,
            "document_id": str(document.id),
            "document_type": name,
            "revision": number,
            "trigger": event.kind,
            "event_key": event.event_key,
            "event_payload": event.payload,
            "run_id": str(event.run_id) if event.run_id else None,
            "input_hash": input_hash,
            "template_hash": template_hash,
            "template_source": template,
            "renderer_version": 1,
            "definition": definition.model_dump(mode="json"),
            "dependencies": dependencies,
            "data": context,
            "generation": {"method": "extractive_template", "model_calls": 0, "cost_usd": "0"},
        }
        markdown = (
            f"<!-- Document {document.id}; revision {number}; input {input_hash}; trigger {event.kind} -->\n"
            + markdown
        )
        md_hash, md_location = self.store.put(project_id, markdown.encode())
        json_hash, json_location = self.store.put(
            project_id,
            (json.dumps(manifest, sort_keys=True, ensure_ascii=False, indent=2) + "\n").encode(),
        )
        md = Artifact(
            project_id=project_id,
            run_id=event.run_id,
            task_id=document.task_id,
            kind="document_markdown",
            location=md_location,
            content_hash=md_hash,
        )
        js = Artifact(
            project_id=project_id,
            run_id=event.run_id,
            task_id=document.task_id,
            kind="document_json",
            location=json_location,
            content_hash=json_hash,
        )
        session.add_all([md, js])
        await session.flush()
        revision = DocumentRevision(
            project_id=project_id,
            document_id=document.id,
            revision=number,
            event_key=event.event_key,
            trigger=event.kind,
            run_id=event.run_id,
            title=title,
            input_hash=input_hash,
            template_hash=template_hash,
            markdown_artifact_id=md.id,
            json_artifact_id=js.id,
            dependencies=dependencies,
            manifest=manifest,
        )
        session.add(revision)
        document.version = number
        await session.flush()
        session.add(
            AuditEvent(
                project_id=project_id,
                run_id=event.run_id,
                task_id=document.task_id,
                actor="documentation",
                event="document_revision_created",
                details={
                    "document_id": str(document.id),
                    "revision": number,
                    "input_hash": input_hash,
                },
            )
        )
        return revision

    async def retry(self, project_id: uuid.UUID, event_id: uuid.UUID) -> list[uuid.UUID]:
        async with self.db.transaction() as session:
            await TaskRepository(session, project_id).project_lock()
            event = await session.scalar(
                select(DocumentationEvent).where(
                    DocumentationEvent.id == event_id, DocumentationEvent.project_id == project_id
                )
            )
            if event is None or event.status != "failed":
                raise ValueError("Failed documentation event not found")
            event.attempts, event.status, event.error = 0, "pending", None
        return await self.process_event(project_id, event_id)

    async def history(self, project_id: uuid.UUID, document_id: uuid.UUID) -> list[dict[str, Any]]:
        async with self.db.transaction() as session:
            return [
                row_dict(row)
                for row in await session.scalars(
                    select(DocumentRevision)
                    .where(
                        DocumentRevision.project_id == project_id,
                        DocumentRevision.document_id == document_id,
                    )
                    .order_by(DocumentRevision.revision)
                )
            ]

    async def read(
        self,
        project_id: uuid.UUID,
        document_id: uuid.UUID,
        *,
        revision: int | None = None,
        format: str = "markdown",
    ) -> str:
        if format not in {"markdown", "json"}:
            raise ValueError("Document format must be markdown or json")
        async with self.db.transaction() as session:
            query = select(DocumentRevision).where(
                DocumentRevision.project_id == project_id,
                DocumentRevision.document_id == document_id,
            )
            if revision is not None:
                query = query.where(DocumentRevision.revision == revision)
            record = await session.scalar(query.order_by(DocumentRevision.revision.desc()).limit(1))
            if record is None:
                raise ValueError("Document revision not found in this project")
            artifact_id = (
                record.markdown_artifact_id if format == "markdown" else record.json_artifact_id
            )
            artifact = await session.scalar(
                select(Artifact).where(
                    Artifact.project_id == project_id, Artifact.id == artifact_id
                )
            )
            assert artifact
            return self.store.read(project_id, artifact.location, artifact.content_hash).decode()
