from __future__ import annotations

import asyncio
import copy
import uuid

import pytest
from sqlalchemy import select

from research_engine.agents.schemas import DecisionAnalysis
from research_engine.db.models import (
    Claim,
    DocumentationEvent,
    Evidence,
    Finding,
    HumanReview,
    ResearchTaskDomain,
)
from research_engine.services.decisions import propose_decisions
from research_engine.services.documentation import (
    DocumentationService,
    DocumentGenerationError,
    enqueue_documentation,
)
from research_engine.services.domains import ensure_domain
from research_engine.services.knowledge import persist_source
from research_engine.services.reporting import project_snapshot
from research_engine.services.reviews import resolve_review
from research_engine.services.tasks import TaskRepository
from research_engine.workers.base import RetrievedSource
from research_engine.workers.synthetic import SyntheticAgents, SyntheticWorker
from research_engine.workflow.engine import Engine

pytestmark = pytest.mark.integration


async def investigation(database, project, settings, config, *, two_domains=False):
    config.limits.max_followups = 0
    worker, agents = SyntheticWorker(), SyntheticAgents()
    async with database.transaction() as session:
        repo = TaskRepository(session, project.id)
        a = await ensure_domain(session, project.id, "Alpha")
        first, _ = await repo.add("Inspect alpha capabilities", domain_ids=[a.id])
        second = None
        if two_domains:
            b = await ensure_domain(session, project.id, "Beta")
            second, _ = await repo.add("Assess beta reliability", domain_ids=[b.id])
    engine = Engine(database, settings, config, worker, agents)
    run = await engine.create_run(project.id, mode="synthetic")
    await engine.invoke(run.id)
    return engine, run, first, second, worker, agents


def register(snapshot):
    return {(d["document_type"], d["scope_key"]): d for d in snapshot["project_documents"]}


def versions(snapshot, document_id):
    return [r for r in snapshot["document_revisions"] if r["document_id"] == document_id]


async def add_finding(
    database, project_id, task_id, store, text="New independent synthetic observation"
):
    async with database.transaction() as session:
        source = await persist_source(
            session,
            project_id,
            RetrievedSource(
                url="https://example.com/" + str(uuid.uuid4()),
                title="New original",
                preservation_permitted=True,
            ),
            text.encode(),
            store,
        )
        claim = Claim(
            project_id=project_id, task_id=task_id, text=text, kind="direct", status="supported"
        )
        session.add(claim)
        await session.flush()
        evidence = Evidence(
            project_id=project_id,
            source_id=source.id,
            claim_id=claim.id,
            locator="p1",
            excerpt=text,
            stance="supporting",
            verification_status="verified",
            provenance={"source_content_hash": source.content_hash},
        )
        session.add(evidence)
        session.add(
            Finding(
                project_id=project_id,
                task_id=task_id,
                claim_id=claim.id,
                text=text,
                status="supported",
            )
        )
    return evidence.id


async def test_all_three_levels_automatic_with_zero_synthesis_calls(
    database, project, settings, config
):
    engine, run, task, _, worker, agents = await investigation(database, project, settings, config)
    snapshot = await project_snapshot(database, project.id)
    assert {d["level"] for d in snapshot["project_documents"]} == {
        "investigation",
        "domain",
        "strategic",
    }
    assert len(snapshot["project_documents"]) == 3
    assert "synthesis" not in agents.calls
    assert all(
        r["manifest"]["generation"]["model_calls"] == 0 for r in snapshot["document_revisions"]
    )
    report = next(d for d in snapshot["project_documents"] if d["level"] == "investigation")
    body = await engine.reports.read(project.id, uuid.UUID(report["id"]))
    assert "Original worker output" in body and "unverified narrative" in body
    assert "#evidence-" in body and "source-verified" in body
    assert len(worker.calls) == 1


async def test_wave_updates_only_affected_domain_and_defers_strategy(
    database, project, settings, config
):
    engine, run, first, second, _, _ = await investigation(
        database, project, settings, config, two_domains=True
    )
    before = await project_snapshot(database, project.id)
    docs = register(before)
    alpha = next(
        d
        for d in before["project_documents"]
        if d["level"] == "domain"
        and versions(before, d["id"])[-1]["manifest"]["data"]["scope"]["name"] == "Alpha"
    )
    beta = next(
        d for d in before["project_documents"] if d["level"] == "domain" and d["id"] != alpha["id"]
    )
    strategic = next(d for d in before["project_documents"] if d["level"] == "strategic")
    assert second
    await add_finding(database, project.id, second.id, engine.documents)
    async with database.transaction() as session:
        await enqueue_documentation(
            session,
            project.id,
            "synthetic-next-wave",
            "wave_completed",
            run_id=run.id,
            payload={"wave": 2},
        )
    await engine.reports.process_pending(project.id)
    after = await project_snapshot(database, project.id)
    assert len(versions(after, alpha["id"])) == len(versions(before, alpha["id"]))
    assert len(versions(after, beta["id"])) == len(versions(before, beta["id"])) + 1
    assert len(versions(after, strategic["id"])) == len(versions(before, strategic["id"]))
    await engine.reports.request(
        project.id, milestone="Synthetic evidence gate", reason="Meaningful test milestone"
    )
    await engine.reports.process_pending(project.id)
    milestone = await project_snapshot(database, project.id)
    assert len(versions(milestone, strategic["id"])) == len(versions(before, strategic["id"])) + 1
    assert len(register(milestone)) == len(docs)


async def test_unchanged_refresh_and_concurrent_replay_do_not_create_versions(
    database, project, settings, config
):
    engine, _, _, _, _, _ = await investigation(database, project, settings, config)
    before = await project_snapshot(database, project.id)
    key = await engine.reports.request(project.id)
    async with database.transaction() as session:
        event = await session.scalar(
            select(DocumentationEvent).where(
                DocumentationEvent.project_id == project.id, DocumentationEvent.event_key == key
            )
        )
        event_id = event.id
    results = await asyncio.gather(
        engine.reports.process_event(project.id, event_id),
        DocumentationService(database, settings.artifact_dir, config.documentation).process_event(
            project.id, event_id
        ),
    )
    assert results == [[], []]
    after = await project_snapshot(database, project.id)
    assert len(after["document_revisions"]) == len(before["document_revisions"])


async def test_human_approval_creates_new_strategic_version_and_preserves_old(
    database, project, settings, config
):
    engine, run, task, _, _, _ = await investigation(database, project, settings, config)
    original = await project_snapshot(database, project.id)
    evidence_id = original["evidence"][0]["id"]
    analysis = DecisionAnalysis.model_validate(
        {
            "proposals": [
                {
                    "logical_key": "mode",
                    "text": "Select a mode",
                    "recommendation": "Use mode A",
                    "alternatives": ["A", "B"],
                    "criteria": ["Evidence"],
                    "evidence_ids": [evidence_id],
                    "opposing_evidence_ids": [],
                    "affected_milestones": ["test"],
                    "roadmap_diff": "Test mode A",
                }
            ],
            "rationale": "Synthetic only",
        }
    )
    async with database.transaction() as session:
        changes = await propose_decisions(session, project.id, analysis, origin_task_id=task.id)
        review = HumanReview(
            project_id=project.id,
            run_id=run.id,
            review_key="document-decision",
            reason="Synthetic decision checkpoint",
            context={"proposed_actions": changes},
        )
        session.add(review)
        await session.flush()
        review_id = review.id
        await enqueue_documentation(
            session,
            project.id,
            "synthetic-proposal-milestone",
            "decision_milestone",
            run_id=run.id,
            payload={"milestone": "decision_proposed"},
        )
    await engine.reports.process_pending(project.id)
    proposed = await project_snapshot(database, project.id)
    document = next(d for d in proposed["project_documents"] if d["level"] == "strategic")
    old = copy.deepcopy(versions(proposed, document["id"])[-1])
    old_bytes = await engine.reports.read(
        project.id, uuid.UUID(document["id"]), revision=old["revision"]
    )
    await resolve_review(database, review_id, "approved", note="Explicit synthetic approval")
    await engine.reports.process_pending(project.id)
    approved = await project_snapshot(database, project.id)
    latest = versions(approved, document["id"])[-1]
    sections = {s["name"]: s["entries"] for s in latest["manifest"]["data"]["sections"]}
    assert sections["approved_decisions"][0]["status"] == "human-approved"
    assert latest["revision"] == old["revision"] + 1
    assert versions(approved, document["id"])[old["revision"] - 1] == old
    assert (
        await engine.reports.read(project.id, uuid.UUID(document["id"]), revision=old["revision"])
        == old_bytes
    )


async def test_template_change_only_versions_that_document_type(
    database, project, settings, config
):
    engine, _, _, _, _, _ = await investigation(database, project, settings, config)
    before = await project_snapshot(database, project.id)
    await engine.reports.configure(
        project.id,
        {
            "templates": {"compact": "# Custom investigation\n{{ scope.name | md }}\n"},
            "document_types": {"investigation_report": {"template": "compact"}},
        },
    )
    await engine.reports.request(project.id)
    await engine.reports.process_pending(project.id)
    after = await project_snapshot(database, project.id)
    for document in before["project_documents"]:
        delta = len(versions(after, document["id"])) - len(versions(before, document["id"]))
        assert delta == (1 if document["level"] == "investigation" else 0)


async def test_document_failure_recovery_never_repeats_completed_worker(
    database, project, settings, config, monkeypatch
):
    config.limits.max_followups = 0
    async with database.transaction() as session:
        await TaskRepository(session, project.id).add("Synthetic report recovery test")
    worker = SyntheticWorker()
    engine = Engine(database, settings, config, worker, SyntheticAgents())
    original_put = engine.reports.store.put
    fail = True

    def fail_domain(project_id, content):
        nonlocal fail
        if fail and b"# Domain review:" in content:
            fail = False
            raise OSError("Synthetic storage failure")
        return original_put(project_id, content)

    monkeypatch.setattr(engine.reports.store, "put", fail_domain)
    run = await engine.create_run(project.id, mode="synthetic")
    with pytest.raises(DocumentGenerationError):
        await engine.invoke(run.id)
    snapshot = await project_snapshot(database, project.id)
    assert snapshot["tasks"][0]["status"] == "completed" and len(worker.calls) == 1
    assert any(e["status"] == "failed" for e in snapshot["documentation_events"])
    restarted_worker = SyntheticWorker()
    await Engine(database, settings, config, restarted_worker, SyntheticAgents()).invoke(
        run.id, resume=True
    )
    recovered = await project_snapshot(database, project.id)
    assert not restarted_worker.calls
    assert all(e["status"] == "completed" for e in recovered["documentation_events"])
    assert len(recovered["project_documents"]) == 3


async def test_cross_project_read_and_domain_membership_rejected(
    database, project, settings, config
):
    engine, _, task, _, _, _ = await investigation(database, project, settings, config)
    snapshot = await project_snapshot(database, project.id)
    doc = uuid.UUID(snapshot["project_documents"][0]["id"])
    with pytest.raises(ValueError):
        await engine.reports.read(uuid.uuid4(), doc)
    from research_engine.services.domains import assign_domains

    async with database.transaction() as session:
        with pytest.raises(ValueError, match="this project"):
            await assign_domains(session, project.id, task.id, [uuid.uuid4()])


async def test_disabled_type_and_bounded_render_failure(database, project, settings, config):
    engine, _, _, _, _, _ = await investigation(database, project, settings, config)
    before = await project_snapshot(database, project.id)
    await engine.reports.configure(
        project.id, {"document_types": {"domain_review": {"enabled": False}}}
    )
    await engine.reports.request(project.id)
    assert await engine.reports.process_pending(project.id) == []
    await engine.reports.configure(
        project.id,
        {
            "templates": {"broken": "{{ forbidden.__class__ }}"},
            "document_types": {"domain_review": {"template": "broken"}},
            "max_render_attempts": 1,
        },
    )
    key = await engine.reports.request(project.id)
    with pytest.raises(DocumentGenerationError):
        await engine.reports.process_pending(project.id)
    async with database.transaction() as session:
        event = await session.scalar(
            select(DocumentationEvent).where(
                DocumentationEvent.project_id == project.id, DocumentationEvent.event_key == key
            )
        )
        event_id = event.id
    with pytest.raises(DocumentGenerationError, match="exhausted"):
        await engine.reports.process_pending(project.id)
    after = await project_snapshot(database, project.id)
    assert len(after["document_revisions"]) == len(before["document_revisions"])
    await engine.reports.configure(project.id, {})
    assert await engine.reports.retry(project.id, event_id) == []


async def test_domain_membership_inherits_for_generated_followups(
    database, project, settings, config
):
    config.limits.max_followups = 1
    async with database.transaction() as session:
        domain = await ensure_domain(session, project.id, "Inherited scope")
        await TaskRepository(session, project.id).add(
            "Inspect inherited synthetic scope", domain_ids=[domain.id]
        )
    engine = Engine(database, settings, config, SyntheticWorker(), SyntheticAgents())
    run = await engine.create_run(project.id, mode="synthetic")
    await engine.invoke(run.id)
    async with database.transaction() as session:
        rows = list(
            await session.scalars(
                select(ResearchTaskDomain).where(ResearchTaskDomain.project_id == project.id)
            )
        )
    assert len(rows) == 2 and all(row.domain_id == domain.id for row in rows)
    snapshot = await project_snapshot(database, project.id)
    domain_doc = next(d for d in snapshot["project_documents"] if d["level"] == "domain")
    assert len(versions(snapshot, domain_doc["id"])) == 2
