from __future__ import annotations

import uuid

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from research_engine.db.models import ResearchDomain, ResearchTaskDomain


async def ensure_domain(session: AsyncSession, project_id: uuid.UUID, name: str) -> ResearchDomain:
    name = name.strip()
    if not name or len(name) > 250:
        raise ValueError("Domain name must contain 1 to 250 characters")
    domain = await session.scalar(
        select(ResearchDomain).where(
            ResearchDomain.project_id == project_id, ResearchDomain.name == name
        )
    )
    if domain is None:
        domain = ResearchDomain(project_id=project_id, name=name)
        session.add(domain)
        await session.flush()
    return domain


async def assign_domains(
    session: AsyncSession, project_id: uuid.UUID, task_id: uuid.UUID, domain_ids: list[uuid.UUID]
) -> None:
    desired = set(domain_ids)
    if not desired:
        raise ValueError("At least one research domain is required")
    found = set(
        await session.scalars(
            select(ResearchDomain.id).where(
                ResearchDomain.project_id == project_id, ResearchDomain.id.in_(desired)
            )
        )
    )
    if desired != found:
        raise ValueError("Domain not found in this project")
    existing = list(
        await session.scalars(
            select(ResearchTaskDomain).where(
                ResearchTaskDomain.project_id == project_id, ResearchTaskDomain.task_id == task_id
            )
        )
    )
    present = {row.domain_id for row in existing}
    if present - desired:
        await session.execute(
            delete(ResearchTaskDomain).where(
                ResearchTaskDomain.project_id == project_id,
                ResearchTaskDomain.task_id == task_id,
                ResearchTaskDomain.domain_id.in_(present - desired),
            )
        )
    for domain_id in desired - present:
        session.add(ResearchTaskDomain(project_id=project_id, task_id=task_id, domain_id=domain_id))
    await session.flush()
