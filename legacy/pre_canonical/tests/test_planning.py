from __future__ import annotations

import json
import uuid

import pytest
from pydantic import ValidationError
from sqlalchemy import delete

from research_engine.agents.schemas import (
    CompletionProposal,
    CriterionAssessment,
    DomainProposal,
    PlannedQuestion,
    StrategicPlan,
    TaskChange,
)
from research_engine.db.models import (
    Base,
    Claim,
    Contradiction,
    Decision,
    DecisionEvidence,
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
from research_engine.workers.synthetic import SyntheticAgents, SyntheticWorker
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
async def test_broad_objective_initial_plan_domain_methodology_and_versions(
    database, project, settings, config
):
    await configure(
        database,
        project,
        methodology={
            "instructions": "Triangulate original publications",
            "critical_constraints": ["No unsupported figures"],
        },
        agent_instructions={"researcher": "Test the strongest alternative"},
        research_depth=3,
        research_breadth=2,
    )
    config.limits.max_followups = 0
    seen = []

    class Worker(SyntheticWorker):
        async def research(self, request):
            seen.append(request)
            return await super().research(request)

    worker = Worker()
    agents = SyntheticAgents()
    engine = Engine(database, settings, config, worker, agents)
    run = await engine.create_run(project.id, mode="synthetic")
    await engine.invoke(run.id)
    data = await project_snapshot(database, project.id)
    assert data["investigation_plans"][0]["stage"] == "initial"
    assert data["investigation_plans"][0]["status"] == "applied"
    assert any(d["name"] == "Technical validation" for d in data["domains"])
    assert data["tasks"][0]["text"] != data["objectives"][0]["text"]
    assert seen[0].brief["methodology"]["instructions"] == "Triangulate original publications"
    assert seen[0].brief["agent_instructions"] == "Test the strongest alternative"
    assert seen[0].research_depth == 3 and seen[0].research_breadth == 2
    assert agents.calls[0] == "director"
    assert agents.calls.count("director") == 2  # initial + one completed wave
    assert len(data["investigation_plans"]) == 2
    assert (
        data["runs"][0]["provenance"]["completion_assessment"]["investigation_status"]
        == "incomplete"
    )
    assert data["objectives"][0]["status"] != "addressed"
    assert data["document_revisions"]
    assert any(d["level"] == "domain" for d in data["project_documents"])


@pytest.mark.integration
async def test_initial_plan_approval_precedes_worker_and_survives_restart(
    database, project, settings, config
):
    await configure(database, project, planning={"approve_initial_plan": True})
    worker = SyntheticWorker()
    engine = Engine(database, settings, config, worker, SyntheticAgents())
    run = await engine.create_run(project.id, mode="synthetic")
    await engine.invoke(run.id)
    assert not worker.calls
    data = await project_snapshot(database, project.id)
    assert not data["tasks"] and data["investigation_plans"][0]["status"] == "proposed"
    review = data["reviews"][0]
    await resolve_review(
        database, uuid.UUID(review["id"]), "approved", note="Approve synthetic plan"
    )
    fresh = SyntheticWorker()
    await Engine(database, settings, config, fresh, SyntheticAgents()).invoke(run.id, resume=True)
    assert fresh.calls
    data = await project_snapshot(database, project.id)
    assert len([p for p in data["investigation_plans"] if p["stage"] == "initial"]) == 1


@pytest.mark.integration
async def test_wave_evidence_changes_backlog_and_documents(database, project, settings, config):
    await configure(database, project)
    config.limits.concurrency = 1
    config.limits.max_followups = 0
    config.limits.max_waves = 2

    class Director(SyntheticAgents):
        async def generate(self, role, context, schema):
            if schema is not StrategicPlan:
                return await super().generate(role, context, schema)
            if context["stage"] == "initial":
                plan = StrategicPlan(
                    strategy="Compare four possible directions",
                    rationale="Initial objective decomposition",
                    domains=[DomainProposal(name="Initial scope", rationale="Seed evidence scope")],
                    questions=[
                        PlannedQuestion(
                            key=str(i),
                            text=text,
                            domains=["Initial scope"],
                            objective_keys=["viability"],
                            reason="Initial plan",
                            priority=90 - i * 20,
                            information_value=1,
                            completion_criteria="Two original independent sources",
                        )
                        for i, text in enumerate(
                            [
                                "Validate the primary evidence base",
                                "Inspect an optional implementation approach",
                                "Check the obsolete expansion scenario",
                                "Evaluate emerging dependency constraints",
                            ]
                        )
                    ],
                )
            elif context["stage"] == "wave:1":
                tasks = context["knowledge"]["tasks"]

                def find(fragment):
                    return next(t["id"] for t in tasks if fragment in t["text"])

                assert context["knowledge"]["findings"]
                plan = StrategicPlan(
                    strategy="New evidence makes dependency constraints decisive",
                    rationale="First-wave original evidence changes expected information value",
                    domains=[
                        DomainProposal(
                            name="Unexpected dependency",
                            rationale="Discovered from first-wave findings",
                        )
                    ],
                    task_changes=[
                        TaskChange(
                            task_id=find("emerging"),
                            action="reprioritise",
                            priority=100,
                            rationale="Material dependency discovered",
                        ),
                        TaskChange(
                            task_id=find("optional"), action="defer", rationale="Low decision value"
                        ),
                        TaskChange(
                            task_id=find("obsolete"),
                            action="cancel",
                            rationale="Scenario invalidated",
                        ),
                    ],
                    questions=[
                        PlannedQuestion(
                            key="new",
                            text="Investigate an entirely new ecosystem dependency",
                            domains=["Unexpected dependency"],
                            objective_keys=["viability"],
                            reason="New evidence",
                            priority=20,
                            information_value=0.8,
                            completion_criteria="Original dependency evidence",
                        )
                    ],
                )
            else:
                plan = StrategicPlan(
                    strategy="Preserve unresolved gaps at execution limit",
                    rationale="Bounded synthetic run",
                )
            return plan, {"provider": "synthetic", "estimated_cost": 0}

    worker = SyntheticWorker()
    engine = Engine(database, settings, config, worker, Director())
    run = await engine.create_run(project.id, mode="synthetic")
    await engine.invoke(run.id)
    data = await project_snapshot(database, project.id)
    by_text = {t["text"]: t for t in data["tasks"]}
    assert by_text["Evaluate emerging dependency constraints"]["priority"] == 100
    assert by_text["Inspect an optional implementation approach"]["status"] == "deferred"
    assert by_text["Check the obsolete expansion scenario"]["status"] == "cancelled"
    assert worker.calls[1] == by_text["Evaluate emerging dependency constraints"]["id"]
    assert len(data["task_revisions"]) >= 8
    domain = next(d for d in data["domains"] if d["name"] == "Unexpected dependency")
    assert any(d["domain_id"] == domain["id"] for d in data["project_documents"])
    assert len([r for r in data["document_revisions"] if r["trigger"] == "research_milestone"]) >= 2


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
    engine = Engine(database, settings, config, SyntheticWorker(), SyntheticAgents())
    run = await engine.create_run(project.id, mode="synthetic")
    await engine._strategic_stage(project.id, run.id, "initial")
    data = await project_snapshot(database, project.id)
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
    engine = Engine(database, settings, config, SyntheticWorker(), SyntheticAgents())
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
    engine = Engine(database, settings, config, SyntheticWorker(), SyntheticAgents())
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
async def test_contradiction_reopens_old_conclusion_and_preserves_history(
    database, project, settings, config
):
    oid = await configure(database, project)
    engine = Engine(database, settings, config, SyntheticWorker(), SyntheticAgents())
    run = await engine.create_run(project.id, mode="synthetic")
    async with database.transaction() as session:
        task, _ = await TaskRepository(session, project.id).add(
            "Previously addressed question", objective_id=oid
        )
        task.provenance = {"run_id": str(run.id)}
        objective = await session.get(ResearchObjective, oid)
        objective.status = "addressed"
        a, claim = await evidence_fixture(session, project.id, task.id)
        session.add(
            Finding(
                project_id=project.id,
                task_id=task.id,
                claim_id=claim.id,
                text=claim.text,
                status="supported",
            )
        )
        decision = Decision(
            project_id=project.id,
            logical_key="approved",
            text="Continue?",
            status="approved",
            recommendation="Continue",
        )
        session.add(decision)
        await session.flush()
        session.add(
            DecisionEvidence(
                project_id=project.id,
                decision_id=decision.id,
                evidence_id=a.id,
                stance="supporting",
            )
        )
        await session.flush()
        await challenge_claims(
            session, project.id, [str(claim.id)], "Contradictory original evidence"
        )
        assert objective.status == "contradictory_evidence"
        assert decision.status == "approved" and decision.details["requires_reconsideration"]
        assert claim.status == "disputed" and a.verification_status == "verified"
    data = await project_snapshot(database, project.id)
    assert data["research_assessments"][0]["state"] == "contradictory_evidence"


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

    engine = Engine(database, settings, config, SyntheticWorker(), Director())
    run = await engine.create_run(project.id, mode="synthetic")
    await engine.invoke(run.id)
    data = await project_snapshot(database, project.id)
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
    engine = Engine(database, settings, config, SyntheticWorker(), SyntheticAgents())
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
async def test_budget_exhaustion_is_an_incomplete_investigation(
    database, project, settings, config
):
    await configure(database, project, planning={"operation_budget": 2})
    config.limits.max_cost = 0.5
    worker = SyntheticWorker()
    engine = Engine(database, settings, config, worker, SyntheticAgents())
    run = await engine.create_run(project.id, mode="synthetic")
    await engine.invoke(run.id)
    data = await project_snapshot(database, project.id)
    assert not worker.calls
    assert data["runs"][0]["stop_reason"] == "budget_exhausted"
    completion = data["runs"][0]["provenance"]["completion_assessment"]
    assert completion["investigation_status"] == "incomplete" and completion["objective_gaps"]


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
async def test_complete_evidence_seed_decision_and_final_human_gate(
    database, project, settings, config
):
    from research_engine.agents.schemas import ClaimProposal, EvidenceProposal, Extraction
    from research_engine.workers.base import RetrievedSource, WorkerResult

    config.limits.max_followups = 0
    oid = await configure(database, project, human_review_gates={"completion": True})
    async with database.transaction() as session:
        objective = await session.get(ResearchObjective, oid)
        objective.provenance = {
            "key": "viability",
            "acceptance_criteria": [
                EvidenceRequirement(key="coverage", text="Check complete scope").model_dump()
            ],
        }
        decision = Decision(
            project_id=project.id,
            logical_key="go",
            text="Proceed or defer?",
            alternatives=["Proceed", "Defer"],
            details={
                "required_evidence": [
                    EvidenceRequirement(key="coverage", text="Compare alternatives").model_dump()
                ],
                "requires_human_approval": True,
            },
        )
        session.add(decision)

    class Worker(SyntheticWorker):
        async def research(self, request):
            self.calls.append(request.task_id)
            return WorkerResult(
                report="The component meets the bounded test scope.",
                provider="synthetic",
                reported_cost=0,
                sources=[
                    RetrievedSource(
                        url=f"https://independent-{i}.example/source",
                        content=f"The component meets the bounded test scope. Independent publication {i}.",
                    )
                    for i in range(2)
                ],
            )

    class Agents(SyntheticAgents):
        async def generate(self, role, context, schema):
            if schema is Extraction:
                return Extraction(
                    claims=[
                        ClaimProposal(
                            text="The component meets the bounded test scope.",
                            kind="direct",
                            jurisdiction=None,
                            time_period=None,
                            units=None,
                            evidence=[
                                EvidenceProposal(
                                    source_url=s["url"],
                                    excerpt="The component meets the bounded test scope.",
                                    locator="first sentence",
                                    stance="supporting",
                                )
                                for s in context["sources"]
                            ],
                        )
                    ],
                    assumptions=[],
                    risks=[],
                    opportunities=[],
                    unresolved_questions=[],
                ), {"provider": "synthetic"}
            if schema is StrategicPlan and context["stage"].startswith("wave"):
                k = context["knowledge"]
                evidence_ids = [e["id"] for e in k["evidence"]]
                targets = [
                    (kind, row["id"])
                    for kind, table in [
                        ("task", "tasks"),
                        ("objective", "objectives"),
                        ("decision", "decisions"),
                    ]
                    for row in k[table]
                ]
                return StrategicPlan(
                    strategy="All bounded evidence criteria have coverage; require human decision",
                    rationale="Independent originals and alternatives assessed",
                    assessments=[
                        CompletionProposal(
                            target_type=kind,
                            target_id=identifier,
                            state="addressed",
                            rationale="Full scope covered by both independent originals",
                            criteria=[
                                CriterionAssessment(
                                    key="coverage",
                                    satisfied=True,
                                    rationale="Scope and alternatives checked",
                                    evidence_ids=evidence_ids,
                                )
                            ],
                            disconfirmation_searched=True,
                        )
                        for kind, identifier in targets
                    ],
                ), {"provider": "synthetic"}
            return await super().generate(role, context, schema)

    worker = Worker()
    engine = Engine(database, settings, config, worker, Agents())
    run = await engine.create_run(project.id, mode="synthetic")
    await engine.invoke(run.id)
    data = await project_snapshot(database, project.id)
    assert data["decisions"][0]["details"]["readiness"] == "addressed"
    assert data["decisions"][0]["status"] == "proposed"
    assert len(data["decision_evidence"]) == 2
    decision_review = next(
        r for r in data["reviews"] if r["review_key"].startswith("decision-ready:")
    )
    await resolve_review(
        database,
        uuid.UUID(decision_review["id"]),
        "approved",
        note="Human decision after evidence review",
    )
    await engine.invoke(run.id, resume=True)
    data = await project_snapshot(database, project.id)
    final_review = next(r for r in data["reviews"] if r["context"].get("completion_gate"))
    assert data["runs"][0]["status"] == "review"
    assert data["runs"][0]["active_started_at"] is None
    before_final_approval = data["runs"][0]["active_seconds"]
    from datetime import timedelta

    from research_engine.db.models import ResearchRun

    async with database.transaction() as session:
        pending_run = await session.get(ResearchRun, run.id)
        assert pending_run.ended_at is None
        pending_run.started_at -= timedelta(days=1)
    await resolve_review(
        database,
        uuid.UUID(final_review["id"]),
        "approved",
        note="Confirm bounded investigation completion",
    )
    await engine.invoke(run.id, resume=True)
    data = await project_snapshot(database, project.id)
    assert data["runs"][0]["status"] == "completed"
    assert (
        data["runs"][0]["provenance"]["completion_assessment"]["investigation_status"]
        == "satisfied"
    )
    assert len(worker.calls) == 1
    assert before_final_approval <= data["runs"][0]["active_seconds"] < before_final_approval + 30


@pytest.mark.integration
async def test_reopened_task_uses_new_worker_receipt_epoch(database, project, settings, config):
    config.limits.max_waves = 2
    config.limits.max_followups = 0
    async with database.transaction() as session:
        task, _ = await TaskRepository(session, project.id).add("Inspect an original conclusion")

    class Director(SyntheticAgents):
        async def generate(self, role, context, schema):
            if schema is StrategicPlan and context["stage"] == "wave:1":
                return StrategicPlan(
                    strategy="Material new evidence requires reopening",
                    rationale="Do not reuse old research results",
                    task_changes=[
                        TaskChange(
                            task_id=str(task.id),
                            action="reopen",
                            rationale="Changed evidence invalidates earlier scope",
                        )
                    ],
                ), {"provider": "synthetic"}
            return await super().generate(role, context, schema)

    worker = SyntheticWorker()
    engine = Engine(database, settings, config, worker, Director())
    run = await engine.create_run(project.id, mode="synthetic")
    await engine.invoke(run.id)
    data = await project_snapshot(database, project.id)
    assert worker.calls == [str(task.id), str(task.id)]
    assert len([e for e in data["execution_history"] if e["agent"] == "researcher"]) == 2
    assert any(e["operation_key"].startswith("epoch:1:") for e in data["execution_history"])
    assert all(b["reserved"] == "0.000000" for b in data["budgets"])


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
    engine = Engine(database, settings, config, SyntheticWorker(), SyntheticAgents())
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


@pytest.mark.integration
async def test_optional_strategic_synthesis_only_runs_at_configured_milestones(
    database, project, settings, config
):
    await configure(
        database, project, planning={"strategic_synthesis_milestones": ["initial", "run_completed"]}
    )
    config.limits.max_followups = 0
    agents = SyntheticAgents()
    engine = Engine(database, settings, config, SyntheticWorker(), agents)
    run = await engine.create_run(project.id, mode="synthetic")
    await engine.invoke(run.id)
    data = await project_snapshot(database, project.id)
    assert agents.calls.count("synthesis") == 2
    outputs = [a for a in data["artifacts"] if a["kind"].startswith("synthesis:")]
    assert len(outputs) == 2 and all(
        a["provenance"]["classification"] == "inference" for a in outputs
    )
    assert all(b["reserved"] == "0.000000" for b in data["budgets"])
