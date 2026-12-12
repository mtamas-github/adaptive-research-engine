"""Project-serialized task creation (project import seeds) and the project lock."""

from __future__ import annotations

import builtins
import hashlib
import re
import uuid
from decimal import Decimal
from difflib import SequenceMatcher

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from research_engine.db.models import (
    AuditEvent,
    ResearchProject,
    ResearchQuestion,
    ResearchTask,
    ResearchTaskDomain,
)
from research_engine.services.domains import assign_domains, ensure_domain


def canonical_text(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.casefold()))


def canonical_key(text: str) -> str:
    return hashlib.sha256(canonical_text(text).encode()).hexdigest()


class TaskRepository:
    def __init__(self, session: AsyncSession, project_id: uuid.UUID) -> None:
        self.session = session
        self.project_id = project_id

    async def project_lock(self) -> None:
        result = await self.session.scalar(
            select(ResearchProject).where(ResearchProject.id == self.project_id).with_for_update()
        )
        if result is None:
            raise ValueError("Project does not exist")

    async def get(self, task_id: uuid.UUID) -> ResearchTask:
        task = await self.session.scalar(
            select(ResearchTask).where(
                ResearchTask.project_id == self.project_id, ResearchTask.id == task_id
            )
        )
        if task is None:
            raise ValueError("Task not found in this project")
        return task

    async def list(self) -> builtins.list[ResearchTask]:
        return list(
            await self.session.scalars(
                select(ResearchTask)
                .where(ResearchTask.project_id == self.project_id)
                .order_by(ResearchTask.created_at, ResearchTask.id)
            )
        )

    async def add(
        self,
        text: str,
        *,
        parent_id: uuid.UUID | None = None,
        depth: int = 0,
        priority: int = 50,
        estimated_cost: Decimal = Decimal("1"),
        information_value: float = 1,
        reason: str = "human request",
        completion_criteria: str = "Source-backed answer or explicit blocker",
        objective_id: uuid.UUID | None = None,
        decision_id: uuid.UUID | None = None,
        similarity: float = 0.94,
        domain_ids: builtins.list[uuid.UUID] | None = None,
    ) -> tuple[ResearchTask, bool]:
        if not canonical_text(text):
            raise ValueError("Task text must contain words")
        if (
            estimated_cost <= 0
            or depth < 0
            or not 0 <= priority <= 100
            or not 0 <= information_value <= 1
        ):
            raise ValueError("Invalid task cost, depth, priority or information value")
        await self.project_lock()
        for task in await self.list():
            if (
                task.canonical_key == canonical_key(text)
                or SequenceMatcher(None, canonical_text(task.text), canonical_text(text)).ratio()
                >= similarity
            ):
                proposed_domains = domain_ids
                if proposed_domains is None and parent_id:
                    proposed_domains = builtins.list(
                        await self.session.scalars(
                            select(ResearchTaskDomain.domain_id).where(
                                ResearchTaskDomain.project_id == self.project_id,
                                ResearchTaskDomain.task_id == parent_id,
                            )
                        )
                    )
                if proposed_domains:
                    current_domains = builtins.list(
                        await self.session.scalars(
                            select(ResearchTaskDomain.domain_id).where(
                                ResearchTaskDomain.project_id == self.project_id,
                                ResearchTaskDomain.task_id == task.id,
                            )
                        )
                    )
                    await assign_domains(
                        self.session,
                        self.project_id,
                        task.id,
                        builtins.list(set(current_domains) | set(proposed_domains)),
                    )
                self.session.add(
                    AuditEvent(
                        project_id=self.project_id,
                        actor="scheduler",
                        event="task_duplicate_merged",
                        task_id=task.id,
                        details={"proposed_key": canonical_key(text), "reason": reason},
                    )
                )
                return task, False
        if parent_id:
            await self.get(parent_id)
        question_id = uuid.uuid4()
        await self.session.execute(
            insert(ResearchQuestion)
            .values(
                id=question_id,
                project_id=self.project_id,
                text=text,
                canonical_key=canonical_key(text),
            )
            .on_conflict_do_nothing(index_elements=["project_id", "canonical_key"])
        )
        question = await self.session.scalar(
            select(ResearchQuestion.id).where(
                ResearchQuestion.project_id == self.project_id,
                ResearchQuestion.canonical_key == canonical_key(text),
            )
        )
        task = ResearchTask(
            project_id=self.project_id,
            text=text,
            question_id=question,
            canonical_key=canonical_key(text),
            parent_id=parent_id,
            objective_id=objective_id,
            decision_id=decision_id,
            depth=depth,
            priority=priority,
            estimated_cost=estimated_cost,
            information_value=information_value,
            reason=reason,
            completion_criteria=completion_criteria,
            status="pending",
            attempt_count=0,
        )
        self.session.add(task)
        await self.session.flush()
        assigned = domain_ids
        if assigned is None and parent_id:
            assigned = builtins.list(
                await self.session.scalars(
                    select(ResearchTaskDomain.domain_id).where(
                        ResearchTaskDomain.project_id == self.project_id,
                        ResearchTaskDomain.task_id == parent_id,
                    )
                )
            )
        if not assigned:
            project = await self.session.get(ResearchProject, self.project_id)
            assert project
            default_name = project.settings.get("documentation", {}).get(
                "default_domain", "General"
            )
            domain = await ensure_domain(self.session, self.project_id, default_name)
            assigned = [domain.id]
        await assign_domains(self.session, self.project_id, task.id, assigned)
        self.session.add(
            AuditEvent(
                project_id=self.project_id,
                task_id=task.id,
                actor="director" if parent_id else "human",
                event="task_created",
                details={"reason": reason, "parent_id": str(parent_id) if parent_id else None},
            )
        )
        return task, True
