"""Deterministic eligibility and project-serialized mutation of the task DAG."""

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

from research_engine.config import WorkflowPolicy
from research_engine.db.models import (
    AuditEvent,
    ResearchProject,
    ResearchQuestion,
    ResearchTask,
    ResearchTaskDependency,
    ResearchTaskDomain,
)
from research_engine.services.domains import assign_domains, ensure_domain


def canonical_text(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.casefold()))


def canonical_key(text: str) -> str:
    return hashlib.sha256(canonical_text(text).encode()).hexdigest()


def would_cycle(
    edges: list[tuple[uuid.UUID, uuid.UUID]], task: uuid.UUID, prerequisite: uuid.UUID
) -> bool:
    pending, seen = [prerequisite], set()
    adjacency: dict[uuid.UUID, list[uuid.UUID]] = {}
    for child, parent in edges:
        adjacency.setdefault(child, []).append(parent)
    while pending:
        current = pending.pop()
        if current == task:
            return True
        if current not in seen:
            seen.add(current)
            pending.extend(adjacency.get(current, []))
    return False


TRANSITIONS = {
    "pending": {"running", "blocked", "cancelled", "deferred", "completed"},
    "running": {"completed", "failed", "blocked", "cancelled", "pending"},
    "failed": {"running", "cancelled", "deferred"},
    "blocked": {"pending", "cancelled", "deferred", "completed"},
    "completed": {"pending"},
    "deferred": {"pending", "cancelled"},
    "cancelled": set(),
}


def valid_actions(status: str) -> list[str]:
    actions = []
    if status in {"pending", "failed", "deferred"}:
        actions.append("reprioritise")
    if status == "pending":
        actions.append("dependencies")
    if status in {"pending", "failed", "blocked"}:
        actions.append("defer")
    if status in {"pending", "failed", "blocked", "deferred"}:
        actions.extend(["cancel", "duplicate"])
    if status in {"completed", "failed", "blocked", "deferred"}:
        actions.append("retry")
    if status in {"completed", "blocked", "deferred"}:
        actions.append("reopen")
    actions.append("assign_domains")
    return actions


def transition(task: ResearchTask, status: str) -> None:
    if status not in TRANSITIONS.get(task.status, set()):
        raise ValueError(f"Invalid task transition: {task.status} -> {status}")
    task.status = status
    task.version += 1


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

    async def retry(self, source_id: uuid.UUID, reason: str, allocation: Decimal) -> ResearchTask:
        """A new execution identity; old task, receipts and budget remain immutable."""
        from research_engine.db.models import TaskRevision
        from research_engine.services.reporting import row_dict

        await self.project_lock()
        source = await self.get(source_id)
        if source.status not in {
            "failed",
            "completed",
            "blocked",
            "deferred",
        } or source.provenance.get("superseded_by"):
            raise ValueError(
                "Retry requires an unresolved terminal task without an existing replacement"
            )
        before = row_dict(source)
        identifier = uuid.uuid4()
        replacement = ResearchTask(
            id=identifier,
            project_id=self.project_id,
            question_id=source.question_id,
            objective_id=source.objective_id,
            decision_id=source.decision_id,
            parent_id=source.parent_id,
            text=source.text,
            canonical_key=canonical_key(f"retry:{identifier}"),
            priority=source.priority,
            information_value=min(1, max(0, source.information_value)),
            estimated_cost=allocation,
            depth=source.depth,
            attempt_count=0,
            status="pending",
            completion_criteria=source.completion_criteria,
            reason=reason,
            provenance={
                k: v
                for k, v in source.provenance.items()
                if k
                in {
                    "objective_ids",
                    "decision_keys",
                    "evidence_requirements",
                    "expected_contribution",
                    "effective_worker_brief",
                }
            }
            | {"retry_of": str(source.id), "knowledge_committed": False},
        )
        self.session.add(replacement)
        await self.session.flush()
        domains = builtins.list(
            await self.session.scalars(
                select(ResearchTaskDomain.domain_id).where(
                    ResearchTaskDomain.project_id == self.project_id,
                    ResearchTaskDomain.task_id == source.id,
                )
            )
        )
        if domains:
            await assign_domains(self.session, self.project_id, replacement.id, domains)
        dependencies = builtins.list(
            await self.session.scalars(
                select(ResearchTaskDependency).where(
                    ResearchTaskDependency.project_id == self.project_id
                )
            )
        )
        for edge in dependencies:
            if edge.task_id == source.id:
                await self.depend(replacement.id, edge.prerequisite_id)
            elif edge.prerequisite_id == source.id:
                child = await self.get(edge.task_id)
                if child.status == "pending":
                    await self.session.delete(edge)
                    await self.session.flush()
                    await self.depend(child.id, replacement.id)
                    self.session.add(
                        TaskRevision(
                            project_id=self.project_id,
                            task_id=child.id,
                            event_key=f"retry:{replacement.id}",
                            rationale=reason,
                            snapshot={
                                "prerequisite_before": str(source.id),
                                "prerequisite_after": str(replacement.id),
                            },
                        )
                    )
        source.provenance = {**source.provenance, "superseded_by": str(replacement.id)}
        source.version += 1
        self.session.add(
            TaskRevision(
                project_id=self.project_id,
                task_id=source.id,
                event_key=f"retry:{replacement.id}",
                rationale=reason,
                snapshot={
                    "before": before,
                    "after": row_dict(source),
                    "replacement": str(replacement.id),
                },
            )
        )
        return replacement

    async def depend(self, task_id: uuid.UUID, prerequisite_id: uuid.UUID) -> None:
        await self.project_lock()
        task = await self.get(task_id)
        await self.get(prerequisite_id)
        if task.status != "pending":
            raise ValueError("Dependencies can only be added to pending tasks")
        edges = list(
            (
                await self.session.execute(
                    select(
                        ResearchTaskDependency.task_id, ResearchTaskDependency.prerequisite_id
                    ).where(ResearchTaskDependency.project_id == self.project_id)
                )
            ).tuples()
        )
        if would_cycle([(a, b) for a, b in edges], task_id, prerequisite_id):
            raise ValueError("Circular dependency detected")
        await self.session.execute(
            insert(ResearchTaskDependency)
            .values(project_id=self.project_id, task_id=task_id, prerequisite_id=prerequisite_id)
            .on_conflict_do_nothing(index_elements=["project_id", "task_id", "prerequisite_id"])
        )

    async def eligible(
        self, policy: WorkflowPolicy, max_retries: int
    ) -> builtins.list[ResearchTask]:
        tasks = await self.list()
        by_id = {t.id: t for t in tasks}
        edges = list(
            (
                await self.session.execute(
                    select(ResearchTaskDependency).where(
                        ResearchTaskDependency.project_id == self.project_id
                    )
                )
            ).scalars()
        )
        eligible = [
            t
            for t in tasks
            if t.status in {"pending", "failed"}
            and not t.provenance.get("requires_recovery")
            and not t.provenance.get("superseded_by")
            and t.attempt_count <= max_retries
            and all(
                by_id[e.prerequisite_id].status == "completed" for e in edges if e.task_id == t.id
            )
        ]

        def score(t: ResearchTask) -> float:
            return (
                policy.priority_weight * t.priority
                + policy.information_weight * min(1, max(0, t.information_value))
                - policy.cost_weight * float(t.estimated_cost)
            )

        return sorted(eligible, key=lambda t: (-score(t), str(t.id)))
