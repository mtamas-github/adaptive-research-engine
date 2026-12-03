from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from research_engine.agents.schemas import DecisionAnalysis
from research_engine.db.models import Decision, DecisionEvidence, Evidence


async def propose_decisions(
    session: AsyncSession,
    project_id: uuid.UUID,
    analysis: DecisionAnalysis,
    *,
    origin_task_id: uuid.UUID | None = None,
) -> list[dict[str, Any]]:
    changes: list[dict[str, Any]] = []
    for proposal in analysis.proposals:
        previous = await session.scalar(
            select(Decision)
            .where(Decision.project_id == project_id, Decision.logical_key == proposal.logical_key)
            .order_by(Decision.version.desc())
            .limit(1)
        )
        if (
            previous
            and previous.recommendation == proposal.recommendation
            and not previous.details.get("requires_reconsideration")
        ):
            continue
        decision = Decision(
            project_id=project_id,
            logical_key=proposal.logical_key,
            version=previous.version + 1 if previous else 1,
            text=proposal.text,
            recommendation=proposal.recommendation,
            alternatives=proposal.alternatives,
            criteria=proposal.criteria,
            affected_milestones=proposal.affected_milestones,
            status="proposed",
            provenance={"task_id": str(origin_task_id)} if origin_task_id else {},
            details={
                **(previous.details if previous else {}),
                "readiness": "evidence_insufficient",
                "requires_reconsideration": False,
                "roadmap_diff": proposal.roadmap_diff,
                "previous_id": str(previous.id) if previous else None,
            },
        )
        session.add(decision)
        await session.flush()
        for stance, ids in (
            ("supporting", proposal.evidence_ids),
            ("opposing", proposal.opposing_evidence_ids),
        ):
            for raw_id in set(ids):
                evidence_id = uuid.UUID(raw_id)
                evidence = await session.scalar(
                    select(Evidence).where(
                        Evidence.id == evidence_id, Evidence.project_id == project_id
                    )
                )
                if evidence is None:
                    raise ValueError("Decision references unknown or cross-project evidence")
                session.add(
                    DecisionEvidence(
                        project_id=project_id,
                        decision_id=decision.id,
                        evidence_id=evidence_id,
                        stance=stance,
                    )
                )
        changes.append(
            {
                "decision_id": str(decision.id),
                "previous_id": str(previous.id) if previous else None,
                "roadmap_diff": proposal.roadmap_diff,
            }
        )
    return changes
