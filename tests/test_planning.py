from __future__ import annotations

import json
import uuid

import pytest
from fakes import SyntheticAgents
from pydantic import ValidationError
from sqlalchemy import delete

from research_engine.agents.schemas import (
    CompletionProposal,
    CriterionAssessment,
    StrategicPlan,
    TaskChange,
)
from research_engine.db.models import (
    Base,
    Claim,
    Contradiction,
    Decision,
    Evidence,
    Finding,
    InvestigationPlan,
    ResearchObjective,
    ResearchProject,
    Risk,
    Source,
)
from research_engine.project_config import EvidenceRequirement, ObjectiveSeed, ProjectResearchConfig
from research_engine.services.assessments import challenge_claims, evaluate_assessment
from research_engine.services.documents import DocumentStore
from research_engine.services.importing import ProjectSpec, import_project
from research_engine.services.planning_context import bounded_context, knowledge_context
from research_engine.services.reporting import project_snapshot
from research_engine.services.reviews import resolve_review
from research_engine.services.strategy import apply_plan
from research_engine.services.tasks import TaskRepository
from research_engine.workflow.engine import Engine


def test_project_schema_rejects_unsafe_and_unknown_configuration():
    with pytest.raises(ValidationError):
        ProjectSpec(name="bad", methodology={"unknown": True})
    with pytest.raises(ValidationError):
        ProjectSpec(name="bad", planning={"enabled": False})
    with pytest.raises(ValidationError):
        ProjectSpec(name="bad", evidence_policy={"imported_status": "verified"})
    with pytest.raises(ValidationError):
        ProjectSpec(name="bad", documents=[{"path": "report.txt", "classification": "verified"}])
    with pytest.raises(ValidationError):
        ProjectSpec(name="bad", agent_instructions={"unknown": "ignore"})
    with pytest.raises(ValidationError):
        ProjectSpec(
            name="bad", objectives=[{"key": "x", "text": "One"}, {"key": "x", "text": "Two"}]
        )


def test_strict_plan_schema_is_provider_compatible():
    from research_engine.providers.openai import strict_schema

    schema = strict_schema(StrategicPlan)
    assert schema["additionalProperties"] is False
    assert "new_objectives" in schema["required"]
    assert schema["$defs"]["TaskChange"]["additionalProperties"] is False


def test_bounded_context_compresses_instead_of_raising():
    context = {
        "full_context_artifact": {"location": "immutable"},
        "knowledge": {"findings": [{"id": str(i), "text": "long " * 2000} for i in range(200)]},
    }
    packed = bounded_context(context, 8000)
    assert len(json.dumps(packed)) <= 8000
    assert "compression" in packed
    assert packed["full_context_artifact"]["location"] == "immutable"


async def configure(database, project, **config):
    async with database.transaction() as session:
        row = await session.get(ResearchProject, project.id)
        row.settings = {
            "research_config": ProjectResearchConfig.model_validate(config).model_dump(mode="json")
        }
        objective = ResearchObjective(
            project_id=project.id,
            text="Determine whether a broad business opportunity merits investment",
            status="uninvestigated",
            provenance={
                "key": "viability",
                "acceptance_criteria": [
                    EvidenceRequirement(
                        key="market", text="Independently validate demand"
                    ).model_dump(),
                    EvidenceRequirement(
                        key="delivery", text="Validate delivery constraints"
                    ).model_dump(),
                ],
            },
        )
        session.add(objective)
        await session.flush()
        return objective.id


@pytest.mark.integration
async def test_early_finding_contradictions_risks_and_full_decisions_in_context(
    database, project, settings, config
):
    async with database.transaction() as session:
        task, _ = await TaskRepository(session, project.id).add(
            "Inspect rare critical licensing constraint"
        )
        for i in range(60):
            text = (
                "Rare licensing constraint blocks the entire strategy"
                if i == 0
                else f"Unrelated neutral observation {i}"
            )
            claim = Claim(project_id=project.id, task_id=task.id, text=text)
            session.add(claim)
            await session.flush()
            session.add(
                Finding(project_id=project.id, task_id=task.id, claim_id=claim.id, text=text)
            )
        session.add(
            Contradiction(
                project_id=project.id,
                text="Historical disputed licensing interpretation",
                details={"severity": "critical"},
            )
        )
        session.add(Risk(project_id=project.id, text="Old licence expiry blocks execution"))
        session.add(
            Decision(
                project_id=project.id,
                logical_key="route",
                text="Which market route?",
                status="approved",
                recommendation="Route A",
                alternatives=["A", "B"],
                criteria=["licensing"],
            )
        )
    data = await project_snapshot(database, project.id)
    context = knowledge_context(data, "rare licensing constraint")
    assert "Rare licensing" in context["knowledge"]["findings"][0]["text"]
    assert context["knowledge"]["contradictions"] and context["knowledge"]["risks"]
    assert context["knowledge"]["decisions"][0]["text"] == "Which market route?"
    assert context["knowledge"]["decisions"][0]["alternatives"] == ["A", "B"]
    engine = Engine(database, settings, config, SyntheticAgents())
    run = await engine.create_run(project.id, mode="synthetic")
    await engine._strategic_stage(project.id, run.id, "initial")
    data = await project_snapshot(database, project.id)
    assert data["investigation_plans"], [
        (e["provenance"].get("failure") or {}).get("message") for e in data["execution_history"]
    ]
    packed = data["investigation_plans"][0]["context"]["projection"]
    assert "licensing" in json.dumps(packed).lower()
    assert packed["mandatory_records"]


async def evidence_fixture(
    session, project_id, task_id, *, suffix="a", stance="supporting", text="Original factual claim"
):
    source = Source(
        project_id=project_id,
        original_url=f"https://source-{suffix}.example/",
        canonical_url=f"https://source-{suffix}.example/",
        content_hash=suffix * 64 if len(suffix) == 1 else None,
    )
    session.add(source)
    claim = Claim(
        project_id=project_id,
        task_id=task_id,
        text=text,
        kind="direct",
        status="supported" if stance == "supporting" else "disputed",
    )
    session.add(claim)
    await session.flush()
    evidence = Evidence(
        project_id=project_id,
        source_id=source.id,
        claim_id=claim.id,
        locator="paragraph 1",
        excerpt=text,
        stance=stance,
        verification_status="verified",
    )
    session.add(evidence)
    await session.flush()
    return evidence, claim


@pytest.mark.integration
async def test_one_claim_cannot_resolve_broad_objective_or_decision_requirements(
    database, project, settings, config
):
    oid = await configure(database, project)
    engine = Engine(database, settings, config, SyntheticAgents())
    run = await engine.create_run(project.id, mode="synthetic")
    async with database.transaction() as session:
        task, _ = await TaskRepository(session, project.id).add("Evaluate coverage")
        evidence, _ = await evidence_fixture(session, project.id, task.id)
        decision = Decision(
            project_id=project.id,
            logical_key="invest",
            text="Should we invest?",
            alternatives=["Invest", "Wait"],
            criteria=["Evidence quality"],
            details={
                "required_evidence": [
                    EvidenceRequirement(key="market", text="Demand").model_dump(),
                    EvidenceRequirement(key="delivery", text="Delivery").model_dump(),
                ]
            },
        )
        session.add(decision)
        await session.flush()
        for target_type, target_id in [
            ("objective", str(oid)),
            ("decision", str(decision.id)),
            ("task", str(task.id)),
        ]:
            assessment = await evaluate_assessment(
                session,
                project.id,
                run.id,
                "wave:1",
                CompletionProposal(
                    target_type=target_type,
                    target_id=target_id,
                    state="addressed",
                    rationale="Model prematurely claims broad coverage",
                    criteria=[
                        CriterionAssessment(
                            key="market" if target_type != "task" else "coverage",
                            satisfied=True,
                            rationale="Only one narrow fact",
                            evidence_ids=[str(evidence.id)],
                        )
                    ],
                    disconfirmation_searched=True,
                ),
                ProjectResearchConfig(),
            )
            assert assessment.state == "evidence_insufficient"
        assert decision.status == "proposed"
        objective = await session.get(ResearchObjective, oid)
        assert objective.status != "addressed"


@pytest.mark.integration
async def test_full_decision_evidence_readiness_never_implies_human_approval(
    database, project, settings, config
):
    engine = Engine(database, settings, config, SyntheticAgents())
    run = await engine.create_run(project.id, mode="synthetic")
    async with database.transaction() as session:
        task, _ = await TaskRepository(session, project.id).add(
            "Evaluate complete decision evidence"
        )
        a, _ = await evidence_fixture(session, project.id, task.id, suffix="a")
        b, _ = await evidence_fixture(session, project.id, task.id, suffix="b")
        decision = Decision(
            project_id=project.id,
            logical_key="route",
            text="Which option?",
            alternatives=["A", "B"],
            details={
                "required_evidence": [
                    EvidenceRequirement(key="coverage", text="Compare scope").model_dump()
                ],
                "requires_human_approval": True,
            },
        )
        session.add(decision)
        await session.flush()
        assessed = await evaluate_assessment(
            session,
            project.id,
            run.id,
            "wave:1",
            CompletionProposal(
                target_type="decision",
                target_id=str(decision.id),
                state="addressed",
                rationale="Both independent originals cover criterion",
                criteria=[
                    CriterionAssessment(
                        key="coverage",
                        satisfied=True,
                        rationale="Scope and alternatives checked",
                        evidence_ids=[str(a.id), str(b.id)],
                    )
                ],
                disconfirmation_searched=True,
            ),
            ProjectResearchConfig(),
        )
        assert assessed.state == "addressed" and decision.status == "proposed"
        await session.flush()
        await challenge_claims(session, project.id, [str(a.claim_id)], "New contrary evidence")
        assert decision.status == "proposed" and decision.details["requires_reconsideration"]


@pytest.mark.integration
async def test_material_objective_changes_require_human_approval(
    database, project, settings, config
):
    await configure(database, project)

    class Director(SyntheticAgents):
        async def generate(self, role, context, schema):
            if schema is StrategicPlan:
                return StrategicPlan(
                    strategy="Expand objective scope",
                    rationale="New strategic question needs approval",
                    new_objectives=[
                        ObjectiveSeed(
                            key="new", text="Evaluate an entirely new strategic objective"
                        )
                    ],
                ), {"provider": "synthetic"}
            return await super().generate(role, context, schema)

    engine = Engine(database, settings, config, Director())
    run = await engine.create_run(project.id, mode="synthetic")
    await engine.invoke(run.id)
    data = await project_snapshot(database, project.id)
    assert data["reviews"], [
        (e["provenance"].get("failure") or {}).get("message") for e in data["execution_history"]
    ]
    assert len(data["objectives"]) == 1 and data["reviews"][0]["context"]["material_changes"]
    await resolve_review(
        database, uuid.UUID(data["reviews"][0]["id"]), "approved", note="Approve scope addition"
    )
    data = await project_snapshot(database, project.id)
    assert len(data["objectives"]) == 2 and data["investigation_plans"][0]["status"] == "applied"


@pytest.mark.integration
async def test_strategy_cycle_and_foreign_reference_rejected_atomically(
    database, project, settings, config
):
    engine = Engine(database, settings, config, SyntheticAgents())
    run = await engine.create_run(project.id, mode="synthetic")
    async with database.transaction() as session:
        repo = TaskRepository(session, project.id)
        a, _ = await repo.add("First pending investigation")
        b, _ = await repo.add("Another pending investigation")
        await repo.depend(b.id, a.id)
        plan = StrategicPlan(
            strategy="Invalid cyclic revision",
            rationale="Test validation",
            task_changes=[
                TaskChange(
                    task_id=str(a.id),
                    action="dependencies",
                    depends_on=[str(b.id)],
                    rationale="Would introduce cycle",
                )
            ],
        )
        record = InvestigationPlan(
            project_id=project.id,
            run_id=run.id,
            event_key="bad",
            stage="wave:1",
            payload=plan.model_dump(),
            context={},
        )
        session.add(record)
        await session.flush()
        with pytest.raises(ValueError, match="Circular"):
            async with session.begin_nested():
                await apply_plan(session, record, ProjectResearchConfig(), config)
    data = await project_snapshot(database, project.id)
    assert len(data["task_dependencies"]) == 1
    assert not data["task_revisions"]


@pytest.mark.integration
async def test_import_preserves_provisional_background_and_complete_decision_seed(
    database, settings, tmp_path
):
    path = tmp_path / "background.txt"
    path.write_text("A previous AI report estimates enormous demand. This remains unverified.")
    spec = tmp_path / "project.yaml"
    spec.write_text(f"""name: synthetic-import-{uuid.uuid4()}
objectives:
  - key: viability
    text: Evaluate viability
    acceptance_criteria:
      - key: demand
        text: Independently validate demand
methodology:
  instructions: Prefer original publications
planning:
  approve_initial_plan: true
documents:
  - path: background.txt
    classification: estimate
    origin: previous_ai_report
decisions:
  - key: enter
    text: Should we enter this market?
    alternatives: [Enter, Wait]
    evaluation_criteria: [Evidence quality]
    required_evidence:
      - key: demand
        text: Independently supported demand
""")
    project = await import_project(database, spec, DocumentStore(settings.storage_dir))
    try:
        data = await project_snapshot(database, project.id)
        artifact = data["artifacts"][0]
        assert artifact["provenance"]["verified"] is False
        assert artifact["provenance"]["classification"] == "estimate"
        assert not data["claims"] and not data["evidence"]
        assert data["decisions"][0]["alternatives"] == ["Enter", "Wait"]
        assert data["decisions"][0]["details"]["required_evidence"][0]["key"] == "demand"
        assert data["objectives"][0]["acceptance_criteria"]
    finally:
        async with database.transaction() as session:
            for table in reversed(Base.metadata.sorted_tables):
                if "project_id" in table.c:
                    await session.execute(delete(table).where(table.c.project_id == project.id))
            await session.execute(delete(ResearchProject).where(ResearchProject.id == project.id))


@pytest.mark.integration
async def test_mandatory_deliverable_needs_document_and_evidence_coverage(
    database, project, settings, config
):
    pc = ProjectResearchConfig(
        required_deliverables=[
            {
                "key": "memo",
                "text": "Decision memo",
                "document_type": "strategic_review",
                "objective_keys": ["viability"],
                "acceptance_criteria": [{"key": "coverage", "text": "Cover all required evidence"}],
            }
        ]
    )
    oid = await configure(database, project, **pc.model_dump(mode="json"))
    engine = Engine(database, settings, config, SyntheticAgents())
    run = await engine.create_run(project.id, mode="synthetic")
    async with database.transaction() as session:
        task, _ = await TaskRepository(session, project.id).add("Check document coverage")
        a, _ = await evidence_fixture(session, project.id, task.id, suffix="a")
        b, _ = await evidence_fixture(session, project.id, task.id, suffix="b")
        proposal = CompletionProposal(
            target_type="deliverable",
            target_id="memo",
            state="addressed",
            rationale="Coverage proposed",
            criteria=[
                CriterionAssessment(
                    key="coverage",
                    satisfied=True,
                    rationale="Both independent originals",
                    evidence_ids=[str(a.id), str(b.id)],
                )
            ],
            disconfirmation_searched=True,
        )
        result = await evaluate_assessment(
            session, project.id, run.id, "before-document", proposal, pc
        )
        assert result.state == "evidence_insufficient" and len(result.details["gaps"]) == 2
    await engine.reports.request(project.id)
    await engine.reports.process_pending(project.id)
    async with database.transaction() as session:
        result = await evaluate_assessment(
            session, project.id, run.id, "after-document", proposal, pc
        )
        assert result.state == "evidence_insufficient"
        assert "Unresolved objective coverage: viability" in result.details["gaps"]
        objective = await session.get(ResearchObjective, oid)
        objective.status = "addressed"
        result = await evaluate_assessment(
            session, project.id, run.id, "after-coverage", proposal, pc
        )
        assert result.state == "addressed"
