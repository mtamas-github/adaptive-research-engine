"""Evidence-gated completion proposals; model opinions cannot approve decisions."""

from __future__ import annotations

import uuid
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from research_engine.agents.schemas import CompletionProposal
from research_engine.db.models import (
    Claim,
    Decision,
    DecisionEvidence,
    DocumentRevision,
    Evidence,
    Finding,
    ProjectDocument,
    ResearchAssessment,
    ResearchObjective,
    ResearchQuestion,
    ResearchTask,
    Source,
)
from research_engine.project_config import EvidenceRequirement, ProjectResearchConfig


async def evaluate_assessment(
    session: AsyncSession,
    project_id: uuid.UUID,
    run_id: uuid.UUID,
    event_key: str,
    proposal: CompletionProposal,
    config: ProjectResearchConfig,
) -> ResearchAssessment:
    models: dict[str, Any] = {
        "task": ResearchTask,
        "question": ResearchQuestion,
        "objective": ResearchObjective,
        "decision": Decision,
    }
    target: Any = None
    requirements: list[EvidenceRequirement] = []
    if proposal.target_type == "deliverable":
        seed = next((d for d in config.required_deliverables if d.key == proposal.target_id), None)
        if seed is None:
            raise ValueError("Unknown deliverable assessment target")
        requirements = seed.acceptance_criteria
    else:
        model = models[proposal.target_type]
        target = await session.scalar(
            select(model).where(
                model.project_id == project_id, model.id == uuid.UUID(proposal.target_id)
            )
        )
        if target is None:
            raise ValueError("Unknown or cross-project assessment target")
        raw = (
            target.provenance.get("acceptance_criteria", [])
            if proposal.target_type == "objective"
            else target.details.get("acceptance_criteria", [])
            + target.details.get("required_evidence", [])
            if proposal.target_type == "decision"
            else []
        )
        requirements = [EvidenceRequirement.model_validate(r) for r in raw]
    if not requirements:
        text = (
            target.completion_criteria
            if proposal.target_type == "task"
            else target.text
            if target is not None
            else (seed.text if seed else "Required deliverable coverage")
        )
        requirements = [
            EvidenceRequirement(
                key="coverage",
                text=text,
                min_independent_sources=config.evidence_policy.min_independent_sources,
            )
        ]
    checks = {c.key: c for c in proposal.criteria}
    if len(checks) != len(proposal.criteria):
        raise ValueError("Duplicate criterion assessments")
    evidence = {
        str(e.id): e
        for e in await session.scalars(select(Evidence).where(Evidence.project_id == project_id))
    }
    sources = {
        s.id: s
        for s in await session.scalars(select(Source).where(Source.project_id == project_id))
    }
    claims = {
        c.id: c for c in await session.scalars(select(Claim).where(Claim.project_id == project_id))
    }
    validations: dict[str, Any] = {}
    conflict = False
    for criterion in proposal.criteria:
        for eid in [*criterion.evidence_ids, *criterion.opposing_evidence_ids]:
            if eid not in evidence:
                raise ValueError("Unknown or cross-project assessment evidence")
    for required in requirements:
        check = checks.get(required.key)
        supporting: set[str] = set()
        owners: set[str] = set()
        for eid in check.evidence_ids if check else []:
            e = evidence[eid]
            source = sources[e.source_id]
            claim = claims[e.claim_id]
            # Repeated URLs/identical content do not constitute independent corroboration.
            if (
                e.verification_status == "verified"
                and e.stance == "supporting"
                and claim.kind == "direct"
                and claim.status == "supported"
                and not source.canonical_url.startswith("https://documents.invalid/")
            ):
                owner = (
                    source.publisher.casefold().strip()
                    if source.publisher
                    else ".".join((urlsplit(source.canonical_url).hostname or "").split(".")[-2:])
                )
                fingerprint = source.content_hash or source.canonical_url
                if owner and owner not in owners and fingerprint not in supporting:
                    supporting.add(fingerprint)
                    owners.add(owner)
            if claim.status == "disputed":
                conflict = True
        for eid in check.opposing_evidence_ids if check else []:
            if (
                evidence[eid].verification_status == "verified"
                and evidence[eid].stance == "opposing"
            ):
                conflict = True
        validations[required.key] = {
            "satisfied": bool(
                check and check.satisfied and len(supporting) >= required.min_independent_sources
            ),
            "independent_sources": len(supporting),
            "required": required.model_dump(),
            "proposal": check.model_dump() if check else None,
        }
    valid = all(c["satisfied"] for c in validations.values())
    cited_claims = {evidence[eid].claim_id for c in proposal.criteria for eid in c.evidence_ids}
    if any(
        e.claim_id in cited_claims
        and e.stance == "opposing"
        and e.verification_status == "verified"
        for e in evidence.values()
    ):
        conflict = True
    gates: list[str] = []
    if proposal.target_type == "decision":
        for key in target.details.get("dependencies", []):
            dependency = await session.scalar(
                select(Decision)
                .where(Decision.project_id == project_id, Decision.logical_key == key)
                .order_by(Decision.version.desc())
                .limit(1)
            )
            if dependency is None or dependency.details.get("readiness") != "addressed":
                gates.append("Unresolved decision dependency: " + key)
        # Coverage readiness can coexist with open questions only when they were explicitly resolved.
        unresolved = set(target.details.get("unresolved_questions", [])) - set(
            target.details.get("resolved_questions", [])
        )
        if set(proposal.resolved_questions) - unresolved:
            raise ValueError("Decision resolves an unknown open question")
        if unresolved - set(proposal.resolved_questions):
            gates.append("Seed decision still has unresolved questions")
    if proposal.target_type == "deliverable" and seed:
        exists = await session.scalar(
            select(ProjectDocument.id)
            .join(
                DocumentRevision,
                (DocumentRevision.project_id == ProjectDocument.project_id)
                & (DocumentRevision.document_id == ProjectDocument.id),
            )
            .where(
                ProjectDocument.project_id == project_id,
                ProjectDocument.document_type == seed.document_type,
            )
        )
        if not exists:
            gates.append("Required document has not been generated")
        for key in seed.objective_keys:
            objective = await session.scalar(
                select(ResearchObjective).where(
                    ResearchObjective.project_id == project_id,
                    ResearchObjective.provenance["key"].astext == key,
                )
            )
            if objective is None or objective.status != "addressed":
                gates.append("Unresolved objective coverage: " + key)
        for key in seed.decision_keys:
            decision = await session.scalar(
                select(Decision)
                .where(Decision.project_id == project_id, Decision.logical_key == key)
                .order_by(Decision.version.desc())
                .limit(1)
            )
            if decision is None or decision.details.get("readiness") != "addressed":
                gates.append("Unresolved decision coverage: " + key)
    valid = valid and not gates
    if config.evidence_policy.investigate_disconfirmation and not proposal.disconfirmation_searched:
        valid = False
    state = proposal.state
    if conflict:
        state = "contradictory_evidence"
    elif state == "addressed" and not valid:
        state = "evidence_insufficient"
    row = ResearchAssessment(
        project_id=project_id,
        run_id=run_id,
        event_key=event_key,
        target_type=proposal.target_type,
        target_id=proposal.target_id,
        state=state,
        rationale=proposal.rationale,
        details={
            "criteria": validations,
            "gaps": gates,
            "proposed_state": proposal.state,
            "disconfirmation_searched": proposal.disconfirmation_searched,
        },
    )
    session.add(row)
    if proposal.target_type == "objective":
        target.status = state
    elif proposal.target_type == "task":
        target.provenance = {**target.provenance, "assessment_state": state}
        if target.question_id:
            question = await session.get(ResearchQuestion, target.question_id)
            assert question
            question.status = state
    elif proposal.target_type == "question":
        target.status = state
    elif proposal.target_type == "decision":
        for criterion in proposal.criteria:
            for stance, identifiers in (
                ("supporting", criterion.evidence_ids),
                ("opposing", criterion.opposing_evidence_ids),
            ):
                for identifier in set(identifiers):
                    item = evidence[identifier]
                    if item.stance != stance:
                        raise ValueError(
                            "Decision evidence stance does not match original evidence"
                        )
                    existing = await session.scalar(
                        select(DecisionEvidence.id).where(
                            DecisionEvidence.project_id == project_id,
                            DecisionEvidence.decision_id == target.id,
                            DecisionEvidence.evidence_id == item.id,
                            DecisionEvidence.stance == stance,
                        )
                    )
                    if not existing:
                        session.add(
                            DecisionEvidence(
                                project_id=project_id,
                                decision_id=target.id,
                                evidence_id=item.id,
                                stance=stance,
                            )
                        )
        if state == "addressed":
            target.details = {
                **target.details,
                "resolved_questions": sorted(
                    set(target.details.get("resolved_questions", []))
                    | set(proposal.resolved_questions)
                ),
            }
        target.details = {**target.details, "readiness": state, "assessment_event": event_key}
    return row


async def challenge_claims(
    session: AsyncSession, project_id: uuid.UUID, claim_ids: list[str], reason: str
) -> None:
    for identifier in set(claim_ids):
        claim = await session.scalar(
            select(Claim).where(Claim.project_id == project_id, Claim.id == uuid.UUID(identifier))
        )
        if claim is None:
            raise ValueError("Unknown challenged claim")
        claim.status = "disputed"
        claim.provenance = {**claim.provenance, "challenge": reason}
        for finding in await session.scalars(
            select(Finding).where(Finding.project_id == project_id, Finding.claim_id == claim.id)
        ):
            finding.status = "disputed"
        task = await session.get(ResearchTask, claim.task_id)
        assert task
        task.provenance = {**task.provenance, "assessment_state": "contradictory_evidence"}
        objective_ids = set(task.provenance.get("objective_ids", []))
        if task.objective_id:
            objective_ids.add(str(task.objective_id))
        for objective in await session.scalars(
            select(ResearchObjective).where(ResearchObjective.project_id == project_id)
        ):
            assessments = list(
                await session.scalars(
                    select(ResearchAssessment).where(
                        ResearchAssessment.project_id == project_id,
                        ResearchAssessment.target_type == "objective",
                        ResearchAssessment.target_id == str(objective.id),
                    )
                )
            )
            eids = [
                str(e.id)
                for e in await session.scalars(
                    select(Evidence).where(Evidence.claim_id == claim.id)
                )
            ]
            cited = any(
                str(claim.id) in str(a.details) or any(eid in str(a.details) for eid in eids)
                for a in assessments
            )
            if str(objective.id) in objective_ids or cited:
                run_id = task.provenance.get("run_id")
                if run_id:
                    event = f"challenge:{claim.id}"
                    existing = await session.scalar(
                        select(ResearchAssessment.id).where(
                            ResearchAssessment.project_id == project_id,
                            ResearchAssessment.event_key == event,
                            ResearchAssessment.target_type == "objective",
                            ResearchAssessment.target_id == str(objective.id),
                        )
                    )
                    if not existing:
                        session.add(
                            ResearchAssessment(
                                project_id=project_id,
                                run_id=uuid.UUID(run_id),
                                event_key=event,
                                target_type="objective",
                                target_id=str(objective.id),
                                state="contradictory_evidence",
                                rationale=reason,
                                details={
                                    "challenged_claim_id": str(claim.id),
                                    "previous_state": objective.status,
                                },
                            )
                        )
                objective.status = "contradictory_evidence"
                objective.provenance = {
                    **objective.provenance,
                    "reopened_by_claim": str(claim.id),
                    "rationale": reason,
                }
        if task.question_id:
            question = await session.get(ResearchQuestion, task.question_id)
            assert question
            question.status = "contradictory_evidence"
        eids = list(await session.scalars(select(Evidence.id).where(Evidence.claim_id == claim.id)))
        dids = list(
            await session.scalars(
                select(DecisionEvidence.decision_id).where(
                    DecisionEvidence.project_id == project_id,
                    DecisionEvidence.evidence_id.in_(eids),
                )
            )
        )
        for decision in await session.scalars(
            select(Decision).where(Decision.project_id == project_id, Decision.id.in_(dids))
        ):
            decision.details = {
                **decision.details,
                "readiness": "contradictory_evidence",
                "requires_reconsideration": True,
                "challenged_claim_id": str(claim.id),
            }
